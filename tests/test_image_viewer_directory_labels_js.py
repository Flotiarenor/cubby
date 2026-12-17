"""image-viewer 前端目录显示名的无头回归（`tests/js/image_viewer_directory_labels.mjs`）。

锁住展示标签只影响展示：相册卡片 / 子相册瓦片的标题用 `display_name`（缺失回退物理
目录名），卡片 `data.path`、封面 / 缩略图地址与按名称排序仍用物理相对路径。

运行：
    venv/Scripts/python.exe -m unittest tests.test_image_viewer_directory_labels_js -v
"""

import shutil
import subprocess
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HARNESS = PROJECT_ROOT / 'tests' / 'js' / 'image_viewer_directory_labels.mjs'


@unittest.skipUnless(shutil.which('node'), '未检测到 node，跳过 image-viewer 显示名用例')
class ImageViewerDirectoryLabelsJsTest(unittest.TestCase):
    def test_directory_label_display_only(self):
        proc = subprocess.run(
            ['node', str(HARNESS)],
            cwd=str(PROJECT_ROOT), capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=120,
        )
        if proc.returncode != 0:
            self.fail(f'{HARNESS.name} 失败（exit={proc.returncode}）\n'
                      f'--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}')


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
