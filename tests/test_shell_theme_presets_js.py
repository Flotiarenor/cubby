"""现代主题预设与亮/暗切换清理补丁的契约用例（tests/js/shell_theme_presets.mjs）。

运行：
    python -m unittest tests.test_shell_theme_presets_js -v
"""

import shutil
import subprocess
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HARNESS = PROJECT_ROOT / 'tests' / 'js' / 'shell_theme_presets.mjs'


def _node_supports_type_stripping() -> bool:
    node = shutil.which('node')
    if not node:
        return False
    try:
        proc = subprocess.run([node, '--version'], capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    raw = (proc.stdout or '').strip().lstrip('v')
    try:
        major, minor = (int(part) for part in raw.split('.')[:2])
    except ValueError:
        return False
    return (major, minor) >= (22, 6)


@unittest.skipUnless(shutil.which('node'), '未检测到 node，跳过主题预设契约用例')
@unittest.skipUnless(_node_supports_type_stripping(),
                     'node 版本过低（需要 22.6+ 的 --experimental-strip-types）')
class ShellThemePresetsContractTest(unittest.TestCase):
    def test_theme_presets_and_cleanup_contracts(self):
        proc = subprocess.run(
            ['node', '--experimental-strip-types', str(HARNESS)],
            cwd=str(PROJECT_ROOT), capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=120,
        )
        if proc.returncode != 0:
            self.fail(f'主题预设契约用例失败（exit={proc.returncode}）\n'
                      f'--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}')

    def test_harness_reads_real_sources(self):
        presets = PROJECT_ROOT / 'shell' / 'frontend' / 'src' / 'core' / 'theme-presets.ts'
        rules = PROJECT_ROOT / 'shell' / 'frontend' / 'src' / 'core' / 'var-rules.ts'
        for file in (presets, rules, HARNESS):
            self.assertTrue(file.is_file(), f'契约用例引用的文件不存在: {file}')


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
