"""单张作品下载/覆盖（真实 pixiv-sync 插件实例 + 假客户端）的离线用例。

覆盖：
  1. ID / URL / illust_id 参数的解析与非法输入；
  2. 新作品落盘后并入 downloaded_ids、写入 manual 来源并把清单 done 置 1；
  3. 已有文件默认跳过，勾选覆盖时用临时文件替换，失败保留旧文件；
  4. 旧版 ugoira GIF 在重新下载 WebP 后被清理；
  5. 同步任务运行期间拒绝写盘。

运行：
    venv/bin/python -m unittest tests.test_pixiv_sync_manual -v
"""

from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIXIV_BACKEND = PROJECT_ROOT / "plugins" / "pixiv-sync" / "backend"
for _p in (str(PROJECT_ROOT), str(PIXIV_BACKEND), str(PIXIV_BACKEND / "libs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pixiv_mini import PixivError
from pixiv_sync import ugoira as ugoira_mod
from pixiv_sync.gif_convert import convert_gif_to_webp
from pixiv_sync.manual import parse_work_input


def _load_plugin_class():
    main_path = PIXIV_BACKEND / "main.py"
    spec = importlib.util.spec_from_file_location("pixiv_sync_manual_plugin_test", str(main_path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PixivSyncPlugin


class _StaticLimiter:
    def wait(self, stop_event=None):
        pass


class _FakeHost:
    """只记录宿主失效通知；标签 API 不存在时 labels.sync 会自行跳过。"""

    def __init__(self):
        self.invalidated = []

    def invalidate_derived(self, reason=""):
        self.invalidated.append(reason)
        return {"reason": reason}


class _FakeClient:
    """记录每次下载；按 URL 返回可区分的内容，按 replace 语义决定是否覆盖。"""

    def __init__(self):
        self.details = {}
        self.metadata = {}
        self.payloads = {}
        self.calls = []
        self.fail_urls = set()
        self.fail_errors = {}
        self.detail_errors = {}
        self.metadata_errors = {}
        self.stop_events = []

    def set_stop_event(self, event):
        self.stop_events.append(event)

    def illust_detail(self, iid):
        error = self.detail_errors.get(int(iid))
        if error is not None:
            raise error
        detail = self.details.get(int(iid))
        if detail is None:
            raise PixivError(f"HTTP 404: {iid}")
        return {"illust": detail}

    def ugoira_metadata(self, iid):
        error = self.metadata_errors.get(int(iid))
        if error is not None:
            raise error
        return self.metadata[int(iid)]

    def download(self, url, path=".", name=None, replace=False, verify_image=True):
        self.calls.append((url, name, replace))
        error = self.fail_errors.get(url)
        if error is not None:
            raise error
        if url in self.fail_urls:
            raise PixivError(f"download HTTP 404: {url}")
        target = Path(path) / str(name)
        if target.exists() and target.stat().st_size > 0 and not replace:
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.payloads.get(url, b"new-bytes"))
        return True


def _work(iid: int, *, work_type: str = "illust", urls=None, tags=None) -> dict:
    return {
        "id": iid,
        "type": work_type,
        "title": f"w{iid}",
        "page_count": 1,
        "create_date": "2026-01-01T00:00:00+00:00",
        "user": {"id": 1, "name": "A"},
        "urls": urls if urls is not None else [f"https://img/{iid}.jpg"],
        "tags": [{"name": t} for t in (tags or [])],
    }


class SingleDownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugin_class = _load_plugin_class()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / ".cache" / "pixiv-sync").mkdir(parents=True)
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

    def tearDown(self):
        self.plugin.on_unload()
        self._tmp.cleanup()

    def test_parse_input_accepts_id_url_and_query(self):
        self.assertEqual(parse_work_input("153070431"), 153070431)
        self.assertEqual(parse_work_input("https://www.pixiv.net/artworks/153070431"), 153070431)
        self.assertEqual(parse_work_input("https://www.pixiv.net/en/artworks/153070431?x=1"), 153070431)
        self.assertEqual(
            parse_work_input("https://www.pixiv.net/member_illust.php?mode=medium&illust_id=153070431"),
            153070431,
        )
        for bad in ("", "abc", "0", "https://example.com/artworks/153070431"):
            self.assertIsNone(parse_work_input(bad), bad)

    def test_gif_download_converts_to_webp_by_default(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (10, 20, 30)).save(buf, format="GIF")
        self.client.details[909] = _work(909, urls=["https://img/909.gif"])
        self.client.payloads["https://img/909.gif"] = buf.getvalue()

        result = self.plugin.register_api()["download_work"]("909", False)

        self.assertTrue(result["ok"], result)
        folder = self.root / "pixiv" / "A"
        self.assertFalse((folder / "909.gif").exists())
        self.assertTrue((folder / "909.webp").exists())

    def test_gif_download_keeps_gif_when_switch_off(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (10, 20, 30)).save(buf, format="GIF")
        original_setting = self.plugin.setting

        def setting(key, default=None):
            return False if key == "gif_to_webp" else original_setting(key, default)

        with mock.patch.object(self.plugin, "setting", side_effect=setting):
            self.client.details[910] = _work(910, urls=["https://img/910.gif"])
            self.client.payloads["https://img/910.gif"] = buf.getvalue()

            result = self.plugin.register_api()["download_work"]("910", False)

        self.assertTrue(result["ok"], result)
        self.assertTrue((self.root / "pixiv" / "A" / "910.gif").exists())
        self.assertFalse((self.root / "pixiv" / "A" / "910.webp").exists())

    def test_gif_to_webp_preserves_animation(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as td:
            gif = Path(td) / "anim.gif"
            webp = Path(td) / "anim.webp"
            frames = [Image.new("RGB", (4, 4), color) for color in ((1, 2, 3), (4, 5, 6))]
            frames[0].save(gif, format="GIF", save_all=True, append_images=frames[1:],
                           duration=[80, 120], loop=0)
            self.assertTrue(convert_gif_to_webp(gif, webp))
            with Image.open(webp) as out:
                self.assertEqual(out.format, "WEBP")
                self.assertEqual(getattr(out, "n_frames", 1), 2)

    def _wait_idle(self, component, timeout: float = 5.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not component.state().get("busy"):
                return
            time.sleep(0.01)
        self.fail("后台任务未在限定时间内结束")

    def test_gif_batch_converts_then_restores_from_source(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (10, 20, 30)).save(buf, format="GIF")
        gif = buf.getvalue()
        local = self.root / "pixiv" / "A" / "920.gif"
        local.parent.mkdir(parents=True)
        local.write_bytes(gif)
        self.client.payloads["https://img/920.gif"] = gif
        self.plugin.single._store.upsert_work("manual", {
            "id": 920, "type": "illust", "title": "w920", "page_count": 1,
            "create_date": "2026-01-01T00:00:00+00:00",
            "user": {"id": 1, "name": "A"},
            "urls": ["https://img/920.gif"], "tags": [], "done": True,
        }, "available")

        started = self.plugin.register_api()["gif_to_webp_all"]()
        self.assertTrue(started["ok"], started)
        for _ in range(100):
            if not self.plugin.gif_batch.state().get("busy"):
                break
            time.sleep(0.02)
        self.assertTrue((self.root / "pixiv" / "A" / "920.webp").exists())
        self.assertFalse(local.exists())

        started = self.plugin.register_api()["restore_gifs"]()
        self.assertTrue(started["ok"], started)
        for _ in range(100):
            if not self.plugin.gif_batch.state().get("busy"):
                break
            time.sleep(0.02)
        self.assertTrue(local.exists())
        self.assertFalse((self.root / "pixiv" / "A" / "920.webp").exists())

    def test_gif_batch_records_failures_and_retries_single_or_failed(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (10, 20, 30)).save(buf, format="GIF")
        gif = buf.getvalue()
        for iid in (930, 931):
            local = self.root / "pixiv" / "A" / f"{iid}.gif"
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(gif)
            url = f"https://img/{iid}.gif"
            self.client.payloads[url] = gif
            self.plugin.single._store.upsert_work("manual", {
                "id": iid, "type": "illust", "title": f"w{iid}", "page_count": 1,
                "create_date": "2026-01-01T00:00:00+00:00",
                "user": {"id": 1, "name": "A"},
                "urls": [url], "tags": [], "done": True,
            }, "available")
        self.client.fail_urls.update({"https://img/930.gif", "https://img/931.gif"})

        api = self.plugin.register_api()
        started = api["gif_to_webp_all"]()
        self.assertTrue(started["ok"], started)
        self._wait_idle(self.plugin.gif_batch)

        state = self.plugin.gif_batch.state()
        self.assertEqual(state["failure_count"], 2)
        failures = {item["id"]: item for item in state["failures"]}
        self.assertEqual(set(failures), {930, 931})
        for item in failures.values():
            self.assertEqual(item["page"], 0)
            self.assertTrue(item["url"].endswith(".gif"))
            self.assertIn("404", item["reason"])
            self.assertEqual(item["direction"], "to_webp")
        self.assertEqual(state["last_report"]["targets"], 2)
        self.assertEqual(state["last_report"]["completed"], 0, "失败项不能算成功")
        self.assertEqual(state["last_report"]["failed"], 2)
        self.assertEqual(state["last_report"]["mode"], "all")
        self.assertTrue((self.root / "pixiv" / "A" / "930.gif").exists())
        self.assertTrue((self.root / "pixiv" / "A" / "931.gif").exists())
        self.assertFalse((self.root / "pixiv" / "A" / "930.webp").exists())

        class _RunningTask:
            def status(self):
                return {"running": True}

        self.plugin.gif_batch._task = _RunningTask()
        try:
            busy = api["retry_gif_failures"]()
            self.assertFalse(busy["ok"])
            self.assertIn("正在进行", busy["error"])
        finally:
            self.plugin.gif_batch._task = None

        self.client.fail_urls.discard("https://img/930.gif")
        single = api["retry_gif_failure"](930, 0, "to_webp")
        self.assertTrue(single["ok"], single)
        self._wait_idle(self.plugin.gif_batch)
        state = self.plugin.gif_batch.state()
        self.assertEqual([item["id"] for item in state["failures"]], [931])
        self.assertEqual(state["last_report"]["mode"], "retry_one")
        self.assertEqual(state["last_report"]["targets"], 1)
        self.assertEqual(state["last_report"]["completed"], 1)
        self.assertEqual(state["last_report"]["failed"], 0)
        self.assertTrue((self.root / "pixiv" / "A" / "930.webp").exists())
        self.assertFalse((self.root / "pixiv" / "A" / "930.gif").exists())
        self.assertTrue((self.root / "pixiv" / "A" / "931.gif").exists())

        self.client.fail_urls.clear()
        retried = api["retry_gif_failures"]()
        self.assertTrue(retried["ok"], retried)
        self._wait_idle(self.plugin.gif_batch)
        state = self.plugin.gif_batch.state()
        self.assertEqual(state["failures"], [])
        self.assertEqual(state["failure_count"], 0)
        self.assertEqual(state["last_report"]["mode"], "retry_all")
        self.assertEqual(state["last_report"]["targets"], 1)
        self.assertEqual(state["last_report"]["completed"], 1)
        self.assertTrue((self.root / "pixiv" / "A" / "931.webp").exists())

        empty = api["retry_gif_failures"]()
        self.assertFalse(empty["ok"])
        self.assertIn("没有可重试", empty["error"])
        missing = api["retry_gif_failure"](999, 0, "to_webp")
        self.assertFalse(missing["ok"])

    def test_manual_fill_records_failures_and_retries_single_or_failed(self):
        for iid in (840, 841):
            local = self.root / "pixiv" / "A" / f"{iid}.png"
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(b"old-p0")
            self.plugin.single._store.upsert_work("manual", {
                "id": iid, "type": "illust", "title": f"w{iid}", "page_count": 2,
                "create_date": "2026-01-01T00:00:00+00:00",
                "user": {"id": 1, "name": "A"},
                "urls": [f"https://img/{iid}_p0.jpg", f"https://img/{iid}_p1.png"],
                "tags": [], "done": False,
            }, "available")

        api = self.plugin.register_api()
        started = api["fill_missing_pages"]()
        self.assertTrue(started["ok"], started)
        self._wait_idle(self.plugin.manual_fill)

        state = self.plugin.manual_fill.state()
        self.assertEqual(state["failure_count"], 2)
        failures = {item["id"]: item for item in state["failures"]}
        self.assertEqual(set(failures), {840, 841})
        for item in failures.values():
            self.assertIn("404", item["reason"])
        self.assertEqual(state["last_report"]["targets"], 2)
        self.assertEqual(state["last_report"]["completed"], 0)
        self.assertEqual(state["last_report"]["errors"], 2)
        self.assertTrue((self.root / "pixiv" / "A" / "840.png").exists())
        self.assertTrue((self.root / "pixiv" / "A" / "841.png").exists(), "失败保留本地文件")

        def detail(iid: int) -> dict:
            item = _work(iid, urls=[f"https://img/{iid}_p0.jpg", f"https://img/{iid}_p1.png"])
            item["page_count"] = 2
            return item

        self.client.details[840] = detail(840)
        single = api["retry_fill_failure"]("840")
        self.assertTrue(single["ok"], single)
        self._wait_idle(self.plugin.manual_fill)
        state = self.plugin.manual_fill.state()
        self.assertEqual([item["id"] for item in state["failures"]], [841])
        self.assertEqual(state["last_report"]["completed"], 1)
        self.assertTrue(self.plugin.single._store.get_work(840)["done"])
        self.assertTrue((self.root / "pixiv" / "A" / "840" / "840_p1.png").exists())

        self.client.details[841] = detail(841)
        retried = api["retry_fill_failures"]()
        self.assertTrue(retried["ok"], retried)
        self._wait_idle(self.plugin.manual_fill)
        state = self.plugin.manual_fill.state()
        self.assertEqual(state["failures"], [])
        self.assertEqual(state["failure_count"], 0)
        self.assertEqual(state["last_report"]["completed"], 1)
        self.assertTrue(self.plugin.single._store.get_work(841)["done"])
        self.assertTrue((self.root / "pixiv" / "A" / "841" / "841_p1.png").exists())

    def test_fill_missing_normalizes_root_page_and_tracks_progress(self):
        root_file = self.root / "pixiv" / "A" / "808.png"
        root_file.parent.mkdir(parents=True)
        root_file.write_bytes(b"old-p0")
        detail = _work(808, urls=["https://img/808_p0.jpg", "https://img/808_p1.png"])
        detail["page_count"] = 2
        self.client.details[808] = detail
        self.plugin.single._store.upsert_work("manual", {
            "id": 808, "type": "illust", "title": "w808", "page_count": 2,
            "create_date": "2026-01-01T00:00:00+00:00",
            "user": {"id": 1, "name": "A"},
            "urls": detail["urls"], "tags": [], "done": False,
        }, "available")

        result = self.plugin.register_api()["fill_missing_pages"]()
        self.assertTrue(result["ok"], result)
        for _ in range(100):
            if not self.plugin.manual_fill.state().get("busy"):
                break
            time.sleep(0.02)

        folder = self.root / "pixiv" / "A" / "808"
        self.assertFalse(root_file.exists())
        self.assertEqual((folder / "808_p0.png").read_bytes(), b"old-p0")
        self.assertEqual((folder / "808_p1.png").read_bytes(), b"new-bytes")
        self.assertTrue(self.plugin.single._store.get_work(808)["done"])
        self.assertIn(808, self.plugin._load_ids())

    def test_new_work_marks_ids_and_pending_done(self):
        self.client.details[101] = _work(101, tags=["tagA"])
        self.plugin._db().save_pending("following", [{
            "id": 101, "type": "illust", "title": "old", "page_count": 1,
            "create_date": "2026-01-01T00:00:00+00:00",
            "user": {"id": 1, "name": "A"}, "urls": [], "tags": [], "done": False,
        }], {"complete": True})

        result = self.plugin.register_api()["download_work"]("101", False)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["downloaded"], 1)
        target = self.root / "pixiv" / "A" / "101.jpg"
        self.assertEqual(target.read_bytes(), b"new-bytes")
        self.assertIn(101, self.plugin._load_ids())
        items, _ = self.plugin._db().load_pending("following")
        self.assertTrue(next(i["done"] for i in items if i["id"] == 101))
        row = self.plugin.single._store.get_work(101)
        self.assertEqual(row["kind"], "following", "已有清单行沿用原分支")
        self.assertEqual(row["source_state"], "available")
        self.assertEqual(row["urls"], ["https://img/101.jpg"])
        self.assertEqual(row["tags_json"], '["tagA"]')

    def test_new_manual_work_records_source(self):
        self.client.details[707] = _work(707, tags=["t1", "t2"])

        result = self.plugin.register_api()["download_work"]("707", False)

        self.assertTrue(result["ok"], result)
        row = self.plugin.single._store.get_work(707)
        self.assertIsNotNone(row, "不在清单内的作品要写入 manual 来源")
        self.assertEqual(row["kind"], "manual")
        self.assertEqual(row["source_state"], "available")
        self.assertEqual(row["user_id"], 1)
        self.assertEqual(row["urls"], ["https://img/707.jpg"])
        self.assertEqual(row["tags_json"], '["t1", "t2"]')
        self.assertTrue(row["done"])

    def test_existing_file_is_skipped_then_overwritten(self):
        target = self.root / "pixiv" / "A" / "202.jpg"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"old-bytes")
        self.client.details[202] = _work(202)

        skipped = self.plugin.register_api()["download_work"]("202", False)
        self.assertTrue(skipped["ok"], skipped)
        self.assertEqual(skipped["skipped"], 1)
        self.assertEqual(target.read_bytes(), b"old-bytes")
        self.assertEqual(self.client.calls, [])
        row = self.plugin.single._store.get_work(202)
        self.assertEqual(row["kind"], "manual", "跳过下载但已有本地文件时仍补来源")
        self.assertIn(202, self.plugin._load_ids())

        replaced = self.plugin.register_api()["download_work"]("202", True)
        self.assertTrue(replaced["ok"], replaced)
        self.assertEqual(replaced["overwritten"], 1)
        self.assertEqual(target.read_bytes(), b"new-bytes")

    def test_failed_overwrite_keeps_old_file(self):
        target = self.root / "pixiv" / "A" / "303.jpg"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"old-bytes")
        self.client.details[303] = _work(303)
        self.client.fail_urls.add("https://img/303.jpg")

        result = self.plugin.register_api()["download_work"]("303", True)

        self.assertFalse(result["ok"])
        self.assertEqual(target.read_bytes(), b"old-bytes")

    def test_multi_page_download_uses_work_folder(self):
        self.client.details[404] = _work(
            404, urls=["https://img/404.jpg", "https://img/404.png"],
        )
        result = self.plugin.register_api()["download_work"]("404", False)
        self.assertTrue(result["ok"], result)
        folder = self.root / "pixiv" / "A" / "404"
        self.assertEqual((folder / "404_p0.jpg").read_bytes(), b"new-bytes")
        self.assertEqual((folder / "404_p1.png").read_bytes(), b"new-bytes")

    def test_ugoira_replaces_legacy_gif_with_webp(self):
        self.client.details[505] = _work(505, work_type="ugoira", urls=["https://img/505.jpg"])
        self.client.metadata[505] = {"ugoira_metadata": {
            "frames": [{"file": "f1.png", "delay": 100}],
            "zip_urls": {"medium": "https://img/505.zip"},
        }}
        legacy = self.root / "pixiv" / "A" / "505.gif"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"old-gif")

        def fake_convert(zip_path, frames, out_path):
            out_path.write_bytes(b"webp-bytes")
            return len(frames)

        with mock.patch.object(ugoira_mod, "convert", side_effect=fake_convert):
            result = self.plugin.register_api()["download_work"]("505", False)

        self.assertTrue(result["ok"], result)
        self.assertTrue(result["legacy_gif_removed"])
        self.assertEqual((self.root / "pixiv" / "A" / "505.webp").read_bytes(), b"webp-bytes")
        self.assertFalse(legacy.exists())
        row = self.plugin.single._store.get_work(505)
        self.assertEqual(row["kind"], "manual")
        self.assertEqual(row["type"], "ugoira")
        self.assertEqual(row["source_state"], "available")

    def test_running_sync_refuses_manual_download(self):
        self.client.details[606] = _work(606)
        with mock.patch.object(self.plugin.runner, "is_running", return_value=True):
            result = self.plugin.register_api()["download_work"]("606", False)
        self.assertFalse(result["ok"])
        self.assertIn("同步任务", result["error"])

    def test_invalid_input_returns_error(self):
        result = self.plugin.register_api()["download_work"]("not-a-work", False)
        self.assertFalse(result["ok"])
        self.assertIn("作品 ID", result["error"])

    # ---------- R20：已转 WebP 的单页 GIF 不再重下 ----------

    def _gif_bytes(self) -> bytes:
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (10, 20, 30)).save(buf, format="GIF")
        return buf.getvalue()

    def test_already_converted_webp_is_skipped(self):
        gif = self._gif_bytes()
        folder = self.root / "pixiv" / "A"
        folder.mkdir(parents=True)
        webp = folder / "900.webp"
        webp.write_bytes(b"existing-webp")
        self.client.details[900] = _work(900, urls=["https://img/900.gif"])
        self.client.payloads["https://img/900.gif"] = gif

        result = self.plugin.register_api()["download_work"]("900", False)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["downloaded"], 0)
        self.assertEqual(self.client.calls, [])
        self.assertEqual(webp.read_bytes(), b"existing-webp")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["900.webp"])

    def test_already_converted_webp_is_skipped_with_switch_off(self):
        gif = self._gif_bytes()
        folder = self.root / "pixiv" / "A"
        folder.mkdir(parents=True)
        webp = folder / "901.webp"
        webp.write_bytes(b"existing-webp")
        self.client.details[901] = _work(901, urls=["https://img/901.gif"])
        self.client.payloads["https://img/901.gif"] = gif
        original_setting = self.plugin.setting

        def setting(key, default=None):
            return False if key == "gif_to_webp" else original_setting(key, default)

        with mock.patch.object(self.plugin, "setting", side_effect=setting):
            result = self.plugin.register_api()["download_work"]("901", False)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(self.client.calls, [])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["901.webp"])
        self.assertEqual(webp.read_bytes(), b"existing-webp")

    # ---------- R45：跳过路径的 GIF→WebP 计入变更并通知宿主 ----------

    def test_skip_path_converts_gif_and_notifies_host(self):
        gif = self._gif_bytes()
        folder = self.root / "pixiv" / "A"
        folder.mkdir(parents=True)
        local = folder / "902.gif"
        local.write_bytes(gif)
        self.client.details[902] = _work(902, urls=["https://img/902.gif"])
        host = _FakeHost()
        self.plugin._host = host

        result = self.plugin.register_api()["download_work"]("902", False)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["downloaded"], 0)
        self.assertIn("GIF 为 WebP", result["message"])
        self.assertFalse(local.exists())
        self.assertTrue((folder / "902.webp").exists())
        self.assertEqual(host.invalidated, ["单张作品下载"])

    # ---------- R22：限流判据只看 HTTP 状态码 ----------

    def test_rate_limit_detection_requires_http_status(self):
        self.client.detail_errors[951] = PixivError("网络错误，作品 429951 重试耗尽")
        result = self.plugin.register_api()["download_work"]("951", False)
        self.assertFalse(result["ok"])
        self.assertNotIn("限流", result["error"])
        self.assertEqual(self.plugin.session.cooldown_seconds(), 0)

        self.client.detail_errors[952] = PixivError("GET /v1/illust/detail HTTP 429: 952")
        result = self.plugin.register_api()["download_work"]("952", False)
        self.assertFalse(result["ok"])
        self.assertIn("限流", result["error"])
        self.assertGreater(self.plugin.session.cooldown_seconds(), 0)

    def test_ugoira_rate_limit_requires_http_status(self):
        from pixiv_sync import download as download_mod

        task = {"done": 0, "downloaded": 0, "failed": 0, "skipped": 0, "current": ""}
        ids: set = set()
        failed: set = set()
        self.client.metadata_errors[1201] = PixivError("网络错误：作品 4291201 超时")
        download_mod.process_illust(
            self.plugin, _work(1201, work_type="ugoira", urls=["https://img/1201.jpg"]),
            task, ids, failed, self.root / "pixiv" / "A",
        )
        self.assertEqual(task["failed"], 1)
        self.assertNotIn(1201, ids)
        self.assertEqual(self.plugin.session.cooldown_seconds(), 0)

        self.client.metadata_errors[1202] = PixivError("GET /v1/ugoira/metadata HTTP 429: 1202")
        with self.assertRaises(download_mod.RateLimitError):
            download_mod.process_illust(
                self.plugin, _work(1202, work_type="ugoira", urls=["https://img/1202.jpg"]),
                task, ids, failed, self.root / "pixiv" / "A",
            )

    # ---------- R2：运行期切换下载目录后 store 跟随新根 ----------

    def test_root_change_after_load_uses_new_root_db(self):
        new_root = Path(self._tmp.name) / "new-root"
        (new_root / ".cache" / "pixiv-sync").mkdir(parents=True)
        self.client.details[1001] = _work(1001)
        self.plugin._resolved_config = {"download_dir": str(new_root)}
        self.plugin.on_settings_changed({"download_dir"})

        result = self.plugin.register_api()["download_work"]("1001", False)

        self.assertTrue(result["ok"], result)
        self.assertTrue((new_root / "pixiv" / "A" / "1001.jpg").is_file())
        self.assertFalse((self.root / "pixiv" / "A" / "1001.jpg").exists())
        row = self.plugin.single._store.get_work(1001)
        self.assertIsNotNone(row, "来源要写进新根的库")
        self.assertEqual(row["kind"], "manual")
        self.assertEqual(self.plugin.workspace.db().counts("manual"), 1)

    # ---------- R1：单张下载用任务级 client，不用共享缓存 ----------

    def test_download_work_uses_task_scoped_client(self):
        class _Shared:
            def illust_detail(self, iid):
                raise AssertionError("单张下载不该用共享 client")

            def download(self, *args, **kwargs):
                raise AssertionError("单张下载不该用共享 client")

        self.plugin.session._client = _Shared()
        self.plugin.session._injected = False
        self.plugin.session.new_client = lambda: self.client
        self.client.details[1101] = _work(1101)

        result = self.plugin.register_api()["download_work"]("1101", False)

        self.assertTrue(result["ok"], result)
        self.assertTrue((self.root / "pixiv" / "A" / "1101.jpg").is_file())

    # ---------- R1：下载线程池继承任务 client ----------

    def test_download_pool_inherits_task_client(self):
        from pixiv_sync import download as download_mod

        class _Recorder:
            def __init__(self):
                self.calls = []
                self.stop_events = []

            def set_stop_event(self, event):
                self.stop_events.append(event)

            def download(self, url, path=".", name=None, replace=False, verify_image=True):
                self.calls.append((url, name))
                target = Path(path) / str(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"x")
                return True

        shared = _Recorder()
        task_client = _Recorder()
        self.plugin.session._client = shared
        self.plugin.session._injected = False
        self.plugin.session.new_client = lambda: task_client
        self.plugin._db().save_pending("following", [{
            "id": 3301, "type": "illust", "title": "t", "page_count": 1,
            "create_date": "2026-01-01T00:00:00+00:00",
            "user": {"id": 1, "name": "A"},
            "urls": ["https://img/3301.jpg"], "tags": [], "done": False,
        }], {"complete": True})
        ids: set = set()
        failed: set = set()
        task = {"done": 0, "downloaded": 0, "failed": 0, "skipped": 0, "current": ""}

        with self.plugin.session.task_scope() as scoped:
            self.assertIs(scoped, task_client)
            download_mod.download_pending(self.plugin, task, ids, failed, "following")

        self.assertEqual(shared.calls, [], "worker 不能落回共享 client")
        self.assertEqual([c[0] for c in task_client.calls], ["https://img/3301.jpg"])
        self.assertIn(3301, ids)
        self.assertEqual(task["downloaded"], 1)

    # ---------- R20 / R54：download.py 已转换页跳过 ----------

    def test_download_pending_skips_converted_webp_page(self):
        from pixiv_sync import download as download_mod

        folder = self.root / "pixiv" / "A"
        folder.mkdir(parents=True)
        (folder / "3401.webp").write_bytes(b"converted")
        self.client.payloads["https://img/3401.gif"] = self._gif_bytes()
        self.plugin._pixiv_client = self.client
        self.plugin._db().save_pending("following", [{
            "id": 3401, "type": "illust", "title": "t", "page_count": 1,
            "create_date": "2026-01-01T00:00:00+00:00",
            "user": {"id": 1, "name": "A"},
            "urls": ["https://img/3401.gif"], "tags": [], "done": False,
        }], {"complete": True})
        ids: set = set()
        failed: set = set()
        task = {"done": 0, "downloaded": 0, "failed": 0, "skipped": 0, "current": ""}

        download_mod.download_pending(self.plugin, task, ids, failed, "following")

        self.assertEqual(self.client.calls, [], "已是 .webp 的同页不重下")
        self.assertEqual(task["failed"], 0)
        self.assertIn(3401, ids)
        self.assertEqual((folder / "3401.webp").read_bytes(), b"converted")
        self.assertFalse((folder / "3401.gif").exists())

    # ---------- R54：Pillow 缺失返回 False、GIF 时长/循环/无损 ----------

    def test_gif_conversion_missing_pillow_returns_false(self):
        from PIL import Image
        from pixiv_sync import gif_convert as gif_convert_mod

        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            src = folder / "1.gif"
            Image.new("RGB", (4, 4), (1, 2, 3)).save(src, format="GIF")
            before = src.read_bytes()
            with mock.patch.object(gif_convert_mod, "_open_image",
                                   side_effect=RuntimeError("Pillow 不可用")):
                self.assertFalse(gif_convert_mod.convert_gif_to_webp(src, folder / "1.webp"))
                self.assertFalse(gif_convert_mod.convert_downloaded_gif(src))
            self.assertEqual(src.read_bytes(), before)
            self.assertFalse((folder / "1.webp").exists())
            self.assertFalse((folder / "1.webp.tmp").exists())

    def test_gif_to_webp_preserves_durations_loop_and_pixels(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            gif = Path(td) / "anim.gif"
            webp = Path(td) / "anim.webp"
            frames = [Image.new("RGB", (4, 4), color)
                      for color in ((10, 20, 30), (40, 50, 60))]
            frames[0].save(gif, format="GIF", save_all=True, append_images=frames[1:],
                           duration=[80, 120], loop=3)
            self.assertTrue(convert_gif_to_webp(gif, webp))
            with Image.open(gif) as src, Image.open(webp) as out:
                self.assertEqual(out.format, "WEBP")
                self.assertEqual(getattr(out, "n_frames", 1), 2)
                self.assertEqual(int(out.info.get("loop", -1)), 3)
                out_durations = []
                out_pixels = []
                for index in range(out.n_frames):
                    out.seek(index)
                    out.load()
                    out_durations.append(int(out.info.get("duration") or 0))
                    out_pixels.append(out.convert("RGBA").tobytes())
                src_durations = []
                src_pixels = []
                for index in range(src.n_frames):
                    src.seek(index)
                    src.load()
                    src_durations.append(int(src.info.get("duration") or 0))
                    src_pixels.append(src.convert("RGBA").tobytes())
            self.assertEqual(out_durations, [80, 120])
            self.assertEqual(out_durations, src_durations)
            self.assertEqual(out_pixels, src_pixels)

    # ---------- R21：GIF 批量致命失败不吞 ----------

    def _add_gif_work(self, iid: int, *, local_name: str, work_type: str = "illust",
                      url: str | None = None, payload: bytes | None = None):
        folder = self.root / "pixiv" / "A"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / local_name).write_bytes(payload or self._gif_bytes())
        url = url or f"https://img/{iid}.gif"
        self.client.payloads[url] = payload or self._gif_bytes()
        self.plugin.single._store.upsert_work("manual", {
            "id": iid, "type": work_type, "title": f"w{iid}", "page_count": 1,
            "create_date": "2026-01-01T00:00:00+00:00",
            "user": {"id": 1, "name": "A"},
            "urls": [url], "tags": [], "done": True,
        }, "available")
        return folder / local_name, url

    def test_gif_batch_fatal_error_marks_task_failed(self):
        local, url = self._add_gif_work(960, local_name="960.gif")

        def fail_auth():
            raise PixivError("GET /v1/auth HTTP 429: too many requests")

        self.plugin.session.authenticate = fail_auth
        started = self.plugin.register_api()["gif_to_webp_all"]()
        self.assertTrue(started["ok"], started)
        self._wait_idle(self.plugin.gif_batch)

        state = self.plugin.gif_batch.state()
        self.assertIsNotNone(state["last_report"])
        self.assertGreaterEqual(state["last_report"]["targets"], 1)
        task = state["task"]
        self.assertIsNotNone(task)
        self.assertFalse(task["success"], "致命失败不能报 success")
        self.assertTrue(task["errors"])
        self.assertGreater(self.plugin.session.cooldown_seconds(), 0)
        self.assertTrue(local.exists(), "失败保留原 GIF")
        self.assertFalse((local.parent / "960.webp").exists())

    def test_gif_batch_per_item_429_notes_cooldown_and_stops(self):
        local_a, url_a = self._add_gif_work(970, local_name="970.gif")
        local_b, url_b = self._add_gif_work(971, local_name="971.gif")
        self.client.fail_errors[url_a] = PixivError(f"download HTTP 429: {url_a}")
        self.client.fail_errors[url_b] = PixivError(f"download HTTP 429: {url_b}")

        started = self.plugin.register_api()["gif_to_webp_all"]()
        self.assertTrue(started["ok"], started)
        self._wait_idle(self.plugin.gif_batch)

        state = self.plugin.gif_batch.state()
        self.assertEqual(state["last_report"]["targets"], 2)
        self.assertEqual(state["last_report"]["failed"], 1, "429 后停止，后续候选不再尝试")
        self.assertEqual(state["last_report"]["completed"], 0)
        self.assertEqual(len(self.client.calls), 1)
        self.assertGreater(self.plugin.session.cooldown_seconds(), 0)
        self.assertEqual(len(state["failures"]), 1)
        self.assertTrue(local_a.exists())
        self.assertTrue(local_b.exists())
        self.assertFalse((local_a.parent / "970.webp").exists())
        self.assertFalse((local_b.parent / "971.webp").exists())

    # ---------- R54：GIF 候选排除 ugoira ----------

    def test_gif_batch_skips_ugoira_rows(self):
        local, _url = self._add_gif_work(
            980, local_name="980.webp", work_type="ugoira", payload=b"animated-webp",
        )

        started = self.plugin.register_api()["restore_gifs"]()
        self.assertTrue(started["ok"], started)
        self._wait_idle(self.plugin.gif_batch)

        state = self.plugin.gif_batch.state()
        self.assertEqual(state["last_report"]["targets"], 0)
        self.assertEqual(state["failures"], [])
        self.assertEqual(local.read_bytes(), b"animated-webp")
        self.assertFalse((local.parent / "980.gif").exists())
        self.assertEqual(self.client.calls, [])

    # ---------- 混合方向重试、失效重试与批末通知 ----------

    def test_gif_batch_retries_mixed_directions(self):
        gif = self._gif_bytes()
        folder = self.root / "pixiv" / "A"
        folder.mkdir(parents=True)
        (folder / "940.gif").write_bytes(gif)
        (folder / "941.webp").write_bytes(b"webp-old")
        for iid in (940, 941):
            url = f"https://img/{iid}.gif"
            self.client.payloads[url] = gif
            self.client.fail_urls.add(url)
            self.plugin.single._store.upsert_work("manual", {
                "id": iid, "type": "illust", "title": f"w{iid}", "page_count": 1,
                "create_date": "2026-01-01T00:00:00+00:00",
                "user": {"id": 1, "name": "A"},
                "urls": [url], "tags": [], "done": True,
            }, "available")
        api = self.plugin.register_api()
        self.assertTrue(api["gif_to_webp_all"]()["ok"])
        self._wait_idle(self.plugin.gif_batch)
        self.assertTrue(api["restore_gifs"]()["ok"])
        self._wait_idle(self.plugin.gif_batch)
        state = self.plugin.gif_batch.state()
        self.assertEqual(state["failure_count"], 2)
        self.assertEqual({item["direction"] for item in state["failures"]},
                         {"to_webp", "to_gif"})

        self.client.fail_urls.clear()
        retried = api["retry_gif_failures"]()
        self.assertTrue(retried["ok"], retried)
        self._wait_idle(self.plugin.gif_batch)

        state = self.plugin.gif_batch.state()
        self.assertEqual(state["failures"], [])
        self.assertEqual(state["last_report"]["mode"], "retry_all")
        self.assertEqual(state["last_report"]["direction"], "retry")
        self.assertEqual(state["last_report"]["targets"], 2)
        self.assertEqual(state["last_report"]["completed"], 2)
        self.assertEqual(state["last_report"]["failed"], 0)
        self.assertTrue((folder / "940.webp").exists())
        self.assertFalse((folder / "940.gif").exists())
        self.assertTrue((folder / "941.gif").exists())
        self.assertFalse((folder / "941.webp").exists())

    def test_gif_batch_retry_skips_invalid_failure(self):
        local, url = self._add_gif_work(990, local_name="990.gif")
        self.client.fail_urls.add(url)
        api = self.plugin.register_api()
        self.assertTrue(api["gif_to_webp_all"]()["ok"])
        self._wait_idle(self.plugin.gif_batch)
        self.assertEqual(self.plugin.gif_batch.state()["failure_count"], 1)

        local.unlink()
        retried = api["retry_gif_failure"](990, 0, "to_webp")
        self.assertTrue(retried["ok"], retried)
        self._wait_idle(self.plugin.gif_batch)

        state = self.plugin.gif_batch.state()
        self.assertEqual(state["last_report"]["mode"], "retry_one")
        self.assertEqual(state["last_report"]["targets"], 0)
        self.assertEqual(state["last_report"]["completed"], 0)
        self.assertEqual(state["last_report"]["skipped"], 1)
        self.assertEqual(state["failure_count"], 1, "失效项保留失败记录，不计成功")
        self.assertEqual(len(self.client.calls), 1)

    def test_gif_batch_invalidates_host_once_per_batch(self):
        self._add_gif_work(950, local_name="950.gif")
        self._add_gif_work(951, local_name="951.gif")
        host = _FakeHost()
        self.plugin._host = host

        started = self.plugin.register_api()["gif_to_webp_all"]()
        self.assertTrue(started["ok"], started)
        self._wait_idle(self.plugin.gif_batch)

        state = self.plugin.gif_batch.state()
        self.assertEqual(state["last_report"]["completed"], 2)
        self.assertEqual(host.invalidated, ["pixiv-sync:gif-batch"])

    # ---------- R46：补齐缺页重试跳过失效失败项 ----------

    def test_manual_fill_retry_skips_stale_failures(self):
        folder = self.root / "pixiv" / "A"
        folder.mkdir(parents=True)
        for iid in (870, 871):
            (folder / f"{iid}.png").write_bytes(b"old")
            self.plugin.single._store.upsert_work("manual", {
                "id": iid, "type": "illust", "title": f"w{iid}", "page_count": 2,
                "create_date": "2026-01-01T00:00:00+00:00",
                "user": {"id": 1, "name": "A"},
                "urls": [f"https://img/{iid}_p0.jpg", f"https://img/{iid}_p1.png"],
                "tags": [], "done": False,
            }, "available")
        api = self.plugin.register_api()
        self.assertTrue(api["fill_missing_pages"]()["ok"])
        self._wait_idle(self.plugin.manual_fill)
        state = self.plugin.manual_fill.state()
        self.assertEqual(state["failure_count"], 2)

        def mark_done(iid: int):
            row = self.plugin.single._store.get_work(iid)
            self.plugin.single._store.upsert_work(row["kind"], {
                "id": iid, "type": row["type"], "title": row["title"],
                "page_count": row["page_count"], "create_date": row["create_date"],
                "user": {"id": row["user_id"], "name": row["user_name"]},
                "urls": row["urls"], "tags": [], "done": True,
            }, "available")

        mark_done(871)
        retried = api["retry_fill_failure"]("871")
        self.assertTrue(retried["ok"], retried)
        self._wait_idle(self.plugin.manual_fill)
        state = self.plugin.manual_fill.state()
        self.assertEqual(state["last_report"]["completed"], 0)
        self.assertEqual(state["last_report"]["targets"], 0)
        self.assertEqual(state["last_report"]["skipped"], 1)
        self.assertEqual([item["id"] for item in state["failures"]], [870])

        mark_done(870)
        retried = api["retry_fill_failures"]()
        self.assertTrue(retried["ok"], retried)
        self._wait_idle(self.plugin.manual_fill)
        state = self.plugin.manual_fill.state()
        self.assertEqual(state["failures"], [])
        self.assertEqual(state["last_report"]["completed"], 0)
        self.assertEqual(state["last_report"]["skipped"], 1)

    # ---------- R1：补齐缺页取消与取消令牌清理 ----------

    def test_manual_fill_cancel_stops_at_work_boundary(self):
        folder = self.root / "pixiv" / "A"
        folder.mkdir(parents=True)
        for iid in (880, 881, 882):
            (folder / f"{iid}.png").write_bytes(b"old")
            detail = _work(iid, urls=[f"https://img/{iid}_p0.jpg",
                                      f"https://img/{iid}_p1.png"])
            detail["page_count"] = 2
            self.client.details[iid] = detail
            self.plugin.single._store.upsert_work("manual", {
                "id": iid, "type": "illust", "title": f"w{iid}", "page_count": 2,
                "create_date": "2026-01-01T00:00:00+00:00",
                "user": {"id": 1, "name": "A"},
                "urls": detail["urls"], "tags": [], "done": False,
            }, "available")
        original = self.plugin.single.download_work
        calls = []

        def wrapper(*args, **kwargs):
            result = original(*args, **kwargs)
            calls.append(args[0])
            self.plugin.manual_fill.cancel()
            return result

        with mock.patch.object(self.plugin.single, "download_work", side_effect=wrapper):
            api = self.plugin.register_api()
            started = api["fill_missing_pages"]()
            self.assertTrue(started["ok"], started)
            self._wait_idle(self.plugin.manual_fill)

        state = self.plugin.manual_fill.state()
        self.assertEqual(state["task"]["state"], "cancelled")
        self.assertEqual(len(calls), 1, "取消在作品边界生效")
        self.assertEqual(state["last_report"]["completed"], 1)
        self.assertEqual(state["last_report"]["targets"], 3)
        self.assertEqual(state["last_report"]["remaining"], 2)
        self.assertTrue(self.client.stop_events)
        self.assertIsNone(self.client.stop_events[-1], "任务结束时清理 client 取消令牌")

    # ---------- R54：旧根页规范化残留 ----------

    def test_normalize_root_pages_cleans_identical_duplicate_only(self):
        author = self.root / "pixiv" / "A"
        # 860：页 0 与旧根文件内容一致 → 清理旧根副本
        (author / "860").mkdir(parents=True)
        (author / "860" / "860_p0.png").write_bytes(b"same")
        root_same = author / "860.png"
        root_same.write_bytes(b"same")
        # 861：内容不同 → 保留旧根文件
        (author / "861").mkdir(parents=True)
        (author / "861" / "861_p0.png").write_bytes(b"page0-new")
        root_diff = author / "861.png"
        root_diff.write_bytes(b"old-different")
        for iid in (860, 861):
            detail = _work(iid, urls=[f"https://img/{iid}_p0.jpg",
                                      f"https://img/{iid}_p1.png"])
            detail["page_count"] = 2
            self.client.details[iid] = detail
            self.plugin.single._store.upsert_work("manual", {
                "id": iid, "type": "illust", "title": f"w{iid}", "page_count": 2,
                "create_date": "2026-01-01T00:00:00+00:00",
                "user": {"id": 1, "name": "A"},
                "urls": detail["urls"], "tags": [], "done": False,
            }, "available")
        api = self.plugin.register_api()
        for iid in (860, 861):
            result = api["download_work"](str(iid), False)
            self.assertTrue(result["ok"], result)

        self.assertFalse(root_same.exists(), "与第 0 页相同的旧根副本被清理")
        self.assertEqual((author / "860" / "860_p0.png").read_bytes(), b"same")
        self.assertTrue((author / "860" / "860_p1.png").exists())
        self.assertTrue(root_diff.exists(), "内容不同的旧根文件保留")
        self.assertTrue((author / "861" / "861_p1.png").exists())

    # ---------- 互斥：其他维护任务运行中拒绝补齐缺页 ----------

    def test_manual_fill_mutex_with_other_task(self):
        class _RunningTask:
            def status(self):
                return {"running": True}

        self.plugin.manual_fill._task = _RunningTask()
        try:
            api = self.plugin.register_api()
            again = api["fill_missing_pages"]()
            self.assertFalse(again["ok"])
            self.assertIn("正在进行", again["error"])
            gif = api["gif_to_webp_all"]()
            self.assertFalse(gif["ok"])
            self.assertIn("其他维护任务", gif["error"])
            self.assertFalse(api["download_work"]("1", False)["ok"])
        finally:
            self.plugin.manual_fill._task = None


if __name__ == "__main__":
    unittest.main()
