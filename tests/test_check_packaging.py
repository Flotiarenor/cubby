"""`tools/check_packaging.py` 的插件 import 扫描与 HIDDEN_IMPORTS 判定。

为什么需要用例
--------------
这条门禁靠 AST 扫插件源码，兜住"动态加载的插件 import 必须登记 HIDDEN_IMPORTS"。
扫描范围与 import 形态的判定写错时，门禁不会红，只会悄悄变松：

1. `plugins/<name>/tool/**` 是交互式伴侣脚本，不在运行期加载。`collect_data_files`
   照常把它随包分发，但它的 import 不该进入运行期依赖判定
   （`tests/test_no_print_in_runtime.py` 对工具脚本的口径同样是不算运行时）；
2. `from shell.backend import <name>` 必须展开成 `shell.backend.<name>` 再判定 ——
   只记父包名的话，真正的子模块漏登记也查不出来；
3. `from shell.backend import *` 得不到确定的模块名，必须直接报错；
4. `from shell.backend.media_kernel import ...` 要记完整模块名，不能只记父包。

用例全部在临时插件树上构造，不依赖仓库的真实插件目录。

运行：
    python -m unittest tests.test_check_packaging -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.check_packaging import _plugin_imports, _spec_common, check_hidden_imports


class PluginImportScanTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.plugins = self.root / 'plugins'

    def _write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    # ---------- 扫描范围：tool/ 不参与运行期依赖判定 ----------

    def test_tool_imports_are_not_recorded(self):
        """tool/ 里的第三方与 shell.backend import 都不记录，backend/ 里的记录到真实位置。"""
        self._write('plugins/demo/tool/companion.py',
                    'import ghost_backend_third_party\n'
                    'import ghost_tool_third_party\n'
                    'from shell.backend import ghost_tool_module\n'
                    'from shell.backend import *\n')
        self._write('plugins/demo/tool/nested/more.py', 'import ghost_nested_only\n')
        self._write('plugins/demo/backend/main.py',
                    'import ghost_backend_third_party\n'
                    'from shell.backend import tasks\n')

        imports, scan_errors = _plugin_imports(self.plugins)

        self.assertEqual(imports['ghost_backend_third_party'],
                         Path('plugins/demo/backend/main.py'),
                         '同名模块只能记在 backend/ 的出现位置')
        self.assertIn('shell.backend.tasks', imports)
        for ghost in ('ghost_tool_third_party', 'ghost_nested_only', 'shell.backend.ghost_tool_module'):
            with self.subTest(ghost=ghost):
                self.assertNotIn(ghost, imports)
        self.assertNotIn('shell.backend', imports)
        self.assertEqual(scan_errors, [], 'tool/ 里的星号导入不该被当成运行期错误')

    def test_backend_import_only_is_recorded(self):
        self._write('plugins/demo/backend/helper.py', 'import ghost_helper_dep\n')

        imports, scan_errors = _plugin_imports(self.plugins)

        self.assertEqual(scan_errors, [])
        self.assertEqual(imports['ghost_helper_dep'], Path('plugins/demo/backend/helper.py'))

    def test_missing_plugins_dir_returns_empty_scan(self):
        imports, scan_errors = _plugin_imports(self.root / 'no-such-plugins')

        self.assertEqual(imports, {})
        self.assertEqual(scan_errors, [])

    # ---------- import 形态：展开与完整模块名 ----------

    def test_from_shell_backend_import_expands_each_alias(self):
        self._write('plugins/demo/backend/x.py',
                    'from shell.backend import media_kernel, native_kernel\n')

        imports, scan_errors = _plugin_imports(self.plugins)

        self.assertEqual(scan_errors, [])
        self.assertIn('shell.backend.media_kernel', imports)
        self.assertIn('shell.backend.native_kernel', imports)
        self.assertNotIn('shell.backend', imports)

    def test_full_dotted_imports_keep_their_module_name(self):
        self._write('plugins/demo/backend/x.py',
                    'from shell.backend.media_kernel import parse_audio\n'
                    'import shell.backend.native_kernel\n')

        imports, scan_errors = _plugin_imports(self.plugins)

        self.assertEqual(scan_errors, [])
        self.assertIn('shell.backend.media_kernel', imports)
        self.assertIn('shell.backend.native_kernel', imports)
        self.assertNotIn('shell.backend', imports)

    def test_expanded_import_is_judged_against_hidden_imports(self):
        self._write('plugins/demo/backend/x.py', 'from shell.backend import media_kernel\n')

        missing: list = []
        check_hidden_imports(missing, plugins_dir=self.plugins, hidden_imports=['shell.backend.tasks'])
        self.assertEqual(len(missing), 1, missing)
        self.assertIn('shell.backend.media_kernel', missing[0])

        present: list = []
        check_hidden_imports(present, plugins_dir=self.plugins,
                             hidden_imports=['shell.backend.media_kernel'])
        self.assertEqual(present, [])

    def test_star_import_from_shell_backend_is_reported(self):
        self._write('plugins/demo/backend/x.py', 'from shell.backend import *\n')

        imports, scan_errors = _plugin_imports(self.plugins)
        self.assertEqual(imports, {})
        self.assertEqual(len(scan_errors), 1, scan_errors)
        self.assertIn('from shell.backend import *', scan_errors[0])

        errors: list = []
        check_hidden_imports(errors, plugins_dir=self.plugins, hidden_imports=[])
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('from shell.backend import *', errors[0])

    # ---------- 收集范围：tool/ 仍随包分发（现状不变） ----------

    def test_collect_data_files_still_collects_tool_scripts(self):
        """tool/ 只是不参与运行期依赖判定，脚本本身仍要随包分发。"""
        self._write('shell/frontend/dist/index.html', '<html></html>')
        self._write('plugins/demo/manifest.json', '{}')
        self._write('plugins/demo/backend/main.py', '# backend\n')
        self._write('plugins/demo/tool/companion.py', '# 伴侣命令行工具\n')

        datas = _spec_common().collect_data_files(self.root)

        by_source = {
            Path(str(src)).resolve().relative_to(self.root.resolve()).as_posix():
                str(dest).replace('\\', '/')
            for src, dest in datas
        }
        self.assertIn('plugins/demo/backend/main.py', by_source)
        self.assertIn('plugins/demo/tool/companion.py', by_source)
        self.assertEqual(by_source['plugins/demo/tool/companion.py'], 'plugins/demo/tool')

    # ---------- HIDDEN_IMPORTS 登记 ----------

    def test_hidden_imports_registers_kernel_modules(self):
        hidden = list(_spec_common().HIDDEN_IMPORTS)
        for module in ('shell.backend.native_kernel', 'shell.backend.media_kernel'):
            with self.subTest(module=module):
                self.assertIn(module, hidden)


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
