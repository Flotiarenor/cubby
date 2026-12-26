"""运行时禁止依赖 Pillow 的门禁：静态 AST + 屏蔽 PIL 导入的子进程实测。

运行时图像能力只走 ``shell.backend.image_native``（Rust C ABI）或静态品牌资源；
Pillow 仅保留在 requirements-dev.txt 作为开发/测试夹具与对拍 oracle，不得出现在运行时
Python 导入、requirements.txt、HIDDEN_IMPORTS 或随包许可清单里。

静态 AST 覆盖普通 import/from 与字面量 ``__import__``/``importlib.import_module`` 的
PIL/Pillow 根模块；刻意拼接的动态模块名、``exec`` 或按文件路径加载不在静态检查范围，
由屏蔽 PIL 导入的子进程动态调用、运行时审计与产物 PYZ/文件树门禁共同兜底。
"""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _pillow_imports(source: str, filename: str) -> list[str]:
    tree = ast.parse(source, filename=filename)
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split('.')[0].upper() in ('PIL', 'PILLOW'):
                    hits.append(f'{filename}:{node.lineno}: import {alias.name}')
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ''
            if module.split('.')[0].upper() in ('PIL', 'PILLOW'):
                hits.append(f'{filename}:{node.lineno}: from {module} import ...')
        elif isinstance(node, ast.Call):
            func = node.func
            is_dynamic_import = (
                isinstance(func, ast.Name) and func.id == '__import__'
            ) or (
                isinstance(func, ast.Attribute) and func.attr == 'import_module'
            )
            if is_dynamic_import and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str) \
                        and first.value.split('.')[0].upper() in ('PIL', 'PILLOW'):
                    hits.append(f'{filename}:{node.lineno}: dynamic import {first.value!r}')
    return hits


def _runtime_python_files() -> list[Path]:
    files = [PROJECT_ROOT / 'main.py']
    shell_dir = PROJECT_ROOT / 'shell'
    for path in sorted(shell_dir.rglob('*.py')):
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        if '/tests/' in f'/{rel}' or rel.startswith('shell/frontend/'):
            continue
        files.append(path)
    plugins_dir = PROJECT_ROOT / 'plugins'
    for plugin_dir in sorted(plugins_dir.iterdir()):
        if not plugin_dir.is_dir():
            continue
        for path in sorted(plugin_dir.rglob('*.py')):
            rel = path.relative_to(plugin_dir).as_posix()
            if rel.startswith(('tests/', 'test_', 'dev/')):
                continue
            files.append(path)
    android_python = PROJECT_ROOT / 'android' / 'probe' / 'app' / 'src' / 'main' / 'python'
    if android_python.is_dir():
        files.extend(sorted(android_python.rglob('*.py')))
    return files


class NoPillowRuntimeTests(unittest.TestCase):
    def test_runtime_python_does_not_import_pillow(self):
        hits: list[str] = []
        files = _runtime_python_files()
        self.assertIn(PROJECT_ROOT / 'main.py', files)
        self.assertIn(PROJECT_ROOT / 'shell' / 'backend' / 'image_native.py', files)
        self.assertIn(PROJECT_ROOT / 'plugins' / 'image-viewer' / 'backend' / 'thumbs.py', files)
        self.assertIn(PROJECT_ROOT / 'plugins' / 'pixiv-sync' / 'tool' / 'pixiv_purge_non_original.py',
                      files)
        for path in files:
            hits.extend(_pillow_imports(path.read_text(encoding='utf-8'), str(path)))
        self.assertEqual(hits, [], '运行时 Python 不得导入 Pillow')

    def test_requirements_split(self):
        runtime = [
            line.split('#', 1)[0].strip().lower()
            for line in (PROJECT_ROOT / 'requirements.txt').read_text(encoding='utf-8').splitlines()
        ]
        packages = [line.split('==', 1)[0].strip() for line in runtime if line]
        self.assertNotIn('pillow', packages)
        dev = (PROJECT_ROOT / 'requirements-dev.txt').read_text(encoding='utf-8')
        self.assertIn('-r requirements.txt', dev)
        self.assertIn('pillow==13.0.0', dev.lower())

    def test_hidden_imports_and_license_do_not_include_pillow(self):
        spec = importlib.util.spec_from_file_location(
            'cubby_spec_common_no_pillow', PROJECT_ROOT / 'docs' / 'Releases' / 'spec_common.py')
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertNotIn('PIL', module.HIDDEN_IMPORTS)
        self.assertFalse(any(str(name).upper().startswith(('PIL', 'PILLOW'))
                             for name in module.HIDDEN_IMPORTS))
        self.assertIn('shell.backend.image_native', module.HIDDEN_IMPORTS)
        self.assertFalse((PROJECT_ROOT / 'licenses' / 'python' / 'pillow-13.0.0').exists())
        readme = (PROJECT_ROOT / 'licenses' / 'python' / 'README.md').read_text(encoding='utf-8')
        self.assertNotIn('| pillow |', readme.lower())

    def test_runtime_modules_import_and_work_with_pillow_import_blocked(self):
        script = r'''
import importlib.abc
import importlib.util
import json
import os
import sys
import tempfile
import zipfile
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

root = Path(sys.argv[1])

class BlockPillow(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0].upper() in ("PIL", "PILLOW"):
            raise ImportError("Pillow is blocked in runtime test: " + fullname)
        return None

sys.meta_path.insert(0, BlockPillow())
sys.path.insert(0, str(root))

def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, root / relative)
    assert spec is not None and spec.loader is not None, relative
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

import main
from shell.backend import image_native
thumb_cache = load("cubby_runtime_thumb_cache", "shell/backend/thumb_cache.py")
viewer_thumbs = load("cubby_runtime_viewer_thumbs", "plugins/image-viewer/backend/thumbs.py")
cleaner_hashes = load("cubby_runtime_cleaner_hashes", "plugins/image-cleaner/backend/hashes.py")
gif_convert = load("cubby_runtime_gif_convert", "plugins/pixiv-sync/backend/pixiv_sync/gif_convert.py")
sys.path.insert(0, str(root / "plugins" / "pixiv-sync" / "backend"))
sys.path.insert(0, str(root / "plugins" / "pixiv-sync" / "backend" / "libs"))
ugoira = load("cubby_runtime_ugoira", "plugins/pixiv-sync/backend/pixiv_sync/ugoira.py")
jm_mini = load("cubby_runtime_jm_mini", "plugins/manga-library/backend/libs/jm_mini.py")
sys.path.insert(0, str(root / "plugins" / "pixiv-sync" / "tool"))
purge = load("cubby_runtime_purge", "plugins/pixiv-sync/tool/pixiv_purge_non_original.py")

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    src = tmp / "sample.gif"
    src.write_bytes(b"GIF89a" + (2).to_bytes(2, "little") + (3).to_bytes(2, "little"))
    assert main._window_icon_path("Linux") in (None, str(root / "res" / "brand" / "png" / "cubby-blue-256.png"))
    with mock.patch.object(image_native, "dimensions", return_value=(12, 8)):
        assert viewer_thumbs._read_image_size(str(src), 1.0, {}) == (12, 8)
    with mock.patch.object(image_native, "dhash", return_value=0):
        store = cleaner_hashes.DHashStore(lambda: tmp, 4)
        assert store.get(str(src), 1.0) == 0
    converted = SimpleNamespace(data=b"RIFF....WEBP")
    with mock.patch.object(image_native, "gif_to_webp", return_value=converted):
        assert gif_convert.convert_gif_to_webp(src, tmp / "out.webp") is True
    sample_zip = tmp / "ugoira.zip"
    with zipfile.ZipFile(sample_zip, "w") as archive:
        archive.writestr("0000.png", b"frame")
    ugoira_out = tmp / "ugoira.webp"
    with mock.patch.object(image_native, "dimensions", return_value=(16, 12)), \
            mock.patch.object(image_native, "ugoira_to_webp", return_value=converted):
        assert ugoira.convert(sample_zip, [{"file": "0000.png", "delay": 100}], ugoira_out) == 1
    assert ugoira_out.read_bytes() == b"RIFF....WEBP"
    strips = SimpleNamespace(data=b"jpeg-bytes")
    target = tmp / "page.jpg"
    with mock.patch.object(image_native, "reorder_strips", return_value=strips):
        jm_mini.save_image(b"raw", target, scramble_id=0, photo_id=1, source_name="1.jpg")
    assert target.read_bytes() == b"jpeg-bytes"
    assert purge.image_size(src) == (2, 3)
    assert ugoira.MAX_FRAMES == 1000
    cache = thumb_cache.ThumbCache(tmp / "thumbs.db", generator=lambda p: (b"x", "image/jpeg"))
    assert cache.get("a", src) == (b"x", "image/jpeg")

assert not any(name.upper().startswith(("PIL", "PILLOW")) for name in sys.modules), sorted(sys.modules)
print("NO_PILLOW_RUNTIME_OK")
'''
        completed = subprocess.run(
            [sys.executable, '-c', script, str(PROJECT_ROOT)],
            cwd=str(PROJECT_ROOT), capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=120, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn('NO_PILLOW_RUNTIME_OK', completed.stdout)


if __name__ == '__main__':
    unittest.main()
