"""First embedded-Python probe for the Android host.

The real entrypoint will load the writable workspace. This module only proves
the interpreter, native wheels and a loopback Flask server run inside the app.
"""

from __future__ import annotations

import json
import os
import platform
import runpy
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from pathlib import Path

_server = None
_backend_lock = threading.Lock()
_backend: dict[str, str] = {"state": "idle", "url": "", "error": ""}


def environment() -> str:
    return json.dumps(
        {
            "python": sys.version,
            "implementation": platform.python_implementation(),
            "machine": platform.machine(),
            "prefix": sys.prefix,
            "executable": sys.executable,
            "home": os.environ.get("HOME", ""),
            "cwd": os.getcwd(),
        },
        ensure_ascii=False,
    )


def start_hello(port: int = 18082) -> str:
    global _server
    if _server is not None:
        return "already-started"

    from flask import Flask
    from werkzeug.serving import make_server

    app = Flask("cubby_android_probe")

    @app.get("/")
    def index() -> str:
        return (
            "<!doctype html><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<body style='font-family:sans-serif;padding:24px'>"
            "<h1>Embedded Python is running</h1>"
            f"<pre>{sys.version}</pre>"
            "</body>"
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "python": platform.python_version()}

    _server = make_server("127.0.0.1", port, app, threaded=True)
    thread = threading.Thread(target=_server.serve_forever, name="cubby-embedded", daemon=True)
    thread.start()
    return f"http://127.0.0.1:{port}/"


def _write_initial_config(home: Path, port: int) -> None:
    config_dir = home / ".config"
    config_dir.mkdir(parents=True, exist_ok=True)
    target = config_dir / "app.json"
    if target.exists():
        return
    payload = {
        "server": {"host": "127.0.0.1", "port": port, "trusted_hosts": []},
        "directories": {"data_root": str((home / "data").resolve())},
    }
    fd, tmp_name = tempfile.mkstemp(
        dir=str(config_dir),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _run_external_backend(workspace: Path, entry: Path) -> None:
    try:
        runpy.run_path(str(entry), run_name="__main__")
        with _backend_lock:
            if _backend["state"] == "starting":
                _backend.update(state="stopped", error="main.py 已退出")
    except BaseException:
        detail = traceback.format_exc()
        with _backend_lock:
            _backend.update(state="failed", error=detail)
        sys.stderr.write(detail)


def start_backend(
    workspace: str,
    home: str,
    port: int,
    image_library: str = "",
    timeout: float = 45.0,
) -> str:
    """从手机可写目录加载现有 main.py；返回可诊断的 JSON 状态。"""
    workspace_path = Path(workspace).resolve()
    home_path = Path(home).resolve()
    entry = workspace_path / "main.py"
    if not workspace_path.is_dir():
        return json.dumps({"state": "failed", "url": "", "error": f"工作区不存在: {workspace}"}, ensure_ascii=False)
    if not entry.is_file():
        return json.dumps({"state": "failed", "url": "", "error": f"缺少入口: {entry}"}, ensure_ascii=False)

    with _backend_lock:
        if _backend["state"] in ("starting", "ready"):
            return json.dumps(_backend, ensure_ascii=False)
        home_path.mkdir(parents=True, exist_ok=True)
        _write_initial_config(home_path, port)
        os.environ["CUBBY_HOME"] = str(home_path)
        os.environ["CUBBY_NATIVE_KERNEL"] = "off"
        if image_library:
            os.environ["CUBBY_IMAGE_LIBRARY"] = image_library
        os.environ["PYTHONUNBUFFERED"] = "1"
        sys.dont_write_bytecode = True
        if str(workspace_path) not in sys.path:
            sys.path.insert(0, str(workspace_path))
        os.chdir(workspace_path)
        sys.argv = [str(entry), "--web-only"]
        url = f"http://127.0.0.1:{port}/"
        _backend.update(state="starting", url=url, error="")
        threading.Thread(
            target=_run_external_backend,
            args=(workspace_path, entry),
            name="cubby-backend",
            daemon=True,
        ).start()

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _backend_lock:
            snapshot = dict(_backend)
        if snapshot["state"] in ("failed", "stopped"):
            return json.dumps(snapshot, ensure_ascii=False)
        try:
            with urllib.request.urlopen(url + "health", timeout=1) as response:
                if response.status == 200:
                    snapshot.update(state="ready")
                    with _backend_lock:
                        _backend.update(state="ready")
                    return json.dumps(snapshot, ensure_ascii=False)
        except Exception:
            pass
        time.sleep(0.25)
    with _backend_lock:
        snapshot = dict(_backend)
    snapshot.update(state="timeout", error=snapshot["error"] or f"等待 {url}health 超过 {timeout:g} 秒")
    return json.dumps(snapshot, ensure_ascii=False)


def image_status() -> str:
    """诊断用：返回进程内 Rust 图像库是否可加载及 ABI 版本。"""
    from shell.backend.image_native import status
    return json.dumps(status(), ensure_ascii=False)


def image_probe(sample_path: str) -> str:
    """真机冒烟：确认 ctypes 加载、尺寸、缩略图和 dHash 不依赖 Pillow。"""
    from shell.backend import image_native
    image_native.ensure_loadable()
    result = {
        "status": image_native.status(),
        "limits": image_native.default_limits(),
    }
    path = Path(sample_path)
    if path.is_file():
        try:
            result["dimensions"] = list(image_native.dimensions(path))
            thumb = image_native.thumbnail(path, 128, 128, 85)
            result["thumbnail"] = {
                "bytes": len(thumb.data),
                "mime": thumb.mime,
                "width": thumb.width,
                "height": thumb.height,
            }
            result["dhash"] = f"{image_native.dhash(path):016x}"
            raw = path.read_bytes()
            strips = image_native.reorder_strips(raw, 5, 75)
            result["strips"] = {
                "bytes": len(strips.data), "mime": strips.mime,
                "width": strips.width, "height": strips.height,
            }
            gif_path = path.parent / "sample.gif"
            if gif_path.is_file():
                gif = image_native.gif_to_webp(gif_path)
                result["gif_webp"] = {
                    "bytes": len(gif.data), "mime": gif.mime,
                    "width": gif.width, "height": gif.height,
                    "frames": gif.frames,
                }
            frame_paths = [path.parent / f"frame{index}.png" for index in range(3)]
            if all(frame.is_file() for frame in frame_paths):
                ugoira = image_native.ugoira_to_webp(
                    frame_paths, [100, 120, 140], quality=90.0, loop_count=0,
                )
                result["ugoira_webp"] = {
                    "bytes": len(ugoira.data), "mime": ugoira.mime,
                    "width": ugoira.width, "height": ugoira.height,
                    "frames": ugoira.frames,
                }
            result["sample"] = str(path)
        except Exception as error:
            result["error"] = f"{type(error).__name__}: {error}"
    else:
        result["sample"] = f"missing: {path}"
    return json.dumps(result, ensure_ascii=False)
