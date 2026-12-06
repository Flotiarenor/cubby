"""image-viewer「目录索引尚未建立」界面契约的无头回归（tests/js/image_viewer_warming.mjs）。

锁住四件事：warming 时渲染 `.loading` 而不是"暂无相册"；非 warming 时清标记与定时器；
重试次数用尽后落到"点顶栏刷新重试"的可行动文案（不再无限停在加载态）；插件隐藏与销毁
时停掉等待索引的定时器。

运行：
    venv/Scripts/python.exe -m unittest tests.test_image_viewer_warming_js -v
"""

import shutil
import subprocess
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HARNESS = PROJECT_ROOT / 'tests' / 'js' / 'image_viewer_warming.mjs'


@unittest.skipUnless(shutil.which('node'), '未检测到 node，跳过 image-viewer warming 用例')
class ImageViewerWarmingJsTest(unittest.TestCase):
    def test_warming_loading_state_and_retry_exhaustion(self):
        proc = subprocess.run(
            ['node', str(HARNESS)],
            cwd=str(PROJECT_ROOT), capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=120,
        )
        if proc.returncode != 0:
            self.fail(f'image-viewer warming 用例失败（exit={proc.returncode}）\n'
                      f'--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}')


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
