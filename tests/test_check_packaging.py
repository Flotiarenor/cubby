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

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.check_packaging import (
    _artifact_rels,
    _copy_minimal_project,
    _plugin_imports,
    _spec_common,
    check_collect_data_files,
    check_hidden_imports,
)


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
        _copy_minimal_project(self.root)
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
        self.assertIn('shell.backend.image_native', hidden)
        self.assertNotIn('PIL', hidden)


class CollectDataFilesPayloadTests(unittest.TestCase):
    """collect_data_files 的产物契约：当前平台的原生内核 + 许可声明与许可文本。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.spec = _spec_common()

    def test_native_kernel_and_licenses_are_collected_at_expected_targets(self):
        _copy_minimal_project(self.root)
        kernel_rel = self.spec.native_kernel_relative_path()
        image_rel = self.spec.native_image_library_relative_path()
        mesh_agent_rel = self.spec.native_mesh_agent_relative_path()
        netd_rel = self.spec.native_netd_relative_path()
        wintun_rel = self.spec.native_wintun_relative_path()

        artifacts = _artifact_rels(self.spec.collect_data_files(self.root), self.root)

        self.assertIn(kernel_rel, artifacts)
        self.assertEqual(artifacts[kernel_rel], Path(kernel_rel).parent.as_posix())
        self.assertIn(image_rel, artifacts)
        self.assertEqual(artifacts[image_rel], Path(image_rel).parent.as_posix())
        self.assertEqual(artifacts[mesh_agent_rel], Path(mesh_agent_rel).parent.as_posix())
        self.assertEqual(artifacts[netd_rel], Path(netd_rel).parent.as_posix())
        self.assertEqual(Path(image_rel).parent, Path(kernel_rel).parent,
                         '图像库与内核必须落在同一目录')
        self.assertEqual(Path(mesh_agent_rel).parent, Path(kernel_rel).parent,
                         '网络伴生进程与内核必须落在同一目录')
        self.assertEqual(Path(netd_rel).parent, Path(kernel_rel).parent,
                         '网络守护进程与内核必须落在同一目录')
        if wintun_rel is not None:
            self.assertEqual(artifacts[wintun_rel], Path(wintun_rel).parent.as_posix())
        self.assertEqual(artifacts['licenses/THIRD_PARTY_NOTICES.md'], 'licenses')
        self.assertEqual(artifacts['licenses/LICENSE'], 'licenses')
        self.assertEqual(artifacts['licenses/NOTICE'], 'licenses')
        self.assertEqual(artifacts['licenses/THIRD_PARTY_LICENSES.txt'], 'licenses')
        license_artifacts = sorted(
            rel for rel in artifacts if rel.startswith('licenses/')
        )
        self.assertEqual(
            license_artifacts,
            sorted([
                'licenses/LICENSE',
                'licenses/NOTICE',
                'licenses/THIRD_PARTY_NOTICES.md',
                'licenses/THIRD_PARTY_LICENSES.txt',
            ]),
            '发布包 licenses/ 只应收集 4 个契约文件',
        )
        for scattered in (
            'licenses/README.md',
            'licenses/python/demo-1.0/LICENSE',
            'licenses/rust/demo-0.1/LICENSE-MIT',
            'licenses/wintun/LICENSE.txt',
        ):
            with self.subTest(scattered=scattered):
                self.assertNotIn(scattered, artifacts, '原始许可目录不应再随发布包分发')

        expected = self.spec.artifact_required_paths(self.root)
        self.assertEqual(expected[0], kernel_rel)
        self.assertIn(image_rel, expected)
        self.assertIn(mesh_agent_rel, expected)
        self.assertIn(netd_rel, expected)
        if wintun_rel is not None:
            self.assertIn(wintun_rel, expected)
        else:
            self.assertFalse(any('wintun.dll' in path for path in expected),
                             '非 Windows 产物不要求 wintun.dll')
        self.assertIn('licenses/THIRD_PARTY_NOTICES.md', expected)
        self.assertIn('licenses/LICENSE', expected)
        self.assertIn('licenses/NOTICE', expected)
        self.assertIn('licenses/THIRD_PARTY_LICENSES.txt', expected)
        expected_required = {
            kernel_rel,
            image_rel,
            mesh_agent_rel,
            netd_rel,
            'licenses/LICENSE',
            'licenses/NOTICE',
            'licenses/THIRD_PARTY_NOTICES.md',
            'licenses/THIRD_PARTY_LICENSES.txt',
        }
        if wintun_rel is not None:
            expected_required.add(wintun_rel)
        self.assertEqual(
            set(expected),
            expected_required,
            '契约清单应只包含当前平台原生二进制与 4 个发布许可文件',
        )
        for artifact in expected:
            with self.subTest(artifact=artifact):
                self.assertIn(artifact, artifacts)

        native_bins = {rel for rel in artifacts if rel.startswith('native/bin/')}
        expected_bins = {kernel_rel, image_rel, mesh_agent_rel, netd_rel}
        if wintun_rel is not None:
            expected_bins.add(wintun_rel)
        self.assertEqual(native_bins, expected_bins, '其它平台键的产物不能进包')
        leaked = [rel for rel in artifacts if rel.startswith('native/target/')]
        self.assertEqual(leaked, [], 'native/target/ 绝不进包')
        leaked_net = [rel for rel in artifacts if rel.startswith('native/net/target/')]
        self.assertEqual(leaked_net, [], 'native/net/target/ 绝不进包')

    def test_missing_items_fail_with_named_reason(self):
        """每个负例只缺对应一项，其余（含内核与许可）齐全，报错文本要指向缺失项。"""
        kernel_rel = self.spec.native_kernel_relative_path()
        image_rel = self.spec.native_image_library_relative_path()
        mesh_agent_rel = self.spec.native_mesh_agent_relative_path()
        netd_rel = self.spec.native_netd_relative_path()
        wintun_rel = self.spec.native_wintun_relative_path()
        cases = [
            ('shell/frontend/dist/index.html', '前端'),
            ('plugins', '插件'),
            (kernel_rel, '原生内核'),
            (image_rel, '图像库'),
            (mesh_agent_rel, 'cubby-mesh-agent'),
            (netd_rel, 'cubby-netd'),
            ('THIRD_PARTY_NOTICES.md', '许可声明'),
            ('LICENSE', '项目许可正文'),
            ('NOTICE', '项目版权声明'),
            ('licenses/THIRD_PARTY_LICENSES.txt', '聚合'),
        ]
        if wintun_rel is not None:
            cases.append((wintun_rel, 'wintun.dll'))
        for rel, keyword in cases:
            with self.subTest(rel=rel), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_minimal_project(root, kernel_rel)
                victim = root / rel
                if victim.is_dir():
                    shutil.rmtree(victim)
                else:
                    victim.unlink()
                with self.assertRaises(SystemExit) as ctx:
                    self.spec.collect_data_files(root)
                self.assertIn(keyword, str(ctx.exception))

    def test_empty_aggregate_license_fails_collect(self):
        _copy_minimal_project(self.root)
        (self.root / 'licenses' / 'THIRD_PARTY_LICENSES.txt').write_bytes(b'')
        with self.assertRaises(SystemExit) as ctx:
            self.spec.collect_data_files(self.root)
        self.assertIn('THIRD_PARTY_LICENSES.txt', str(ctx.exception))
        self.assertIn('为空', str(ctx.exception))

    def test_unsupported_platform_fails_collect(self):
        _copy_minimal_project(self.root, 'native/bin/fake-key/cubby-kernel')
        with (
            mock.patch.object(self.spec, 'native_kernel_relative_path',
                              side_effect=RuntimeError('不支持的原生内核平台: unknown')),
            self.assertRaises(SystemExit) as ctx,
        ):
            self.spec.collect_data_files(self.root)
        self.assertIn('原生内核', str(ctx.exception))
        self.assertIn('不支持', str(ctx.exception))

    def test_gate_helper_passes_on_minimal_project(self):
        """门禁自身的正反例助手跑一遍应当零错误（助手与收集规则不能漂移）。"""
        errors: list = []
        check_collect_data_files(errors)
        self.assertEqual(errors, [])

    def test_kernel_path_uses_native_platform_mapping(self):
        """内核相对路径来自 native_platform 的单一实现，不在 spec_common 复写映射。"""
        from tools import check_build_tree

        platform_module = check_build_tree._native_platform_module()
        expected = platform_module.kernel_relative_path(platform_module.platform_key())
        self.assertEqual(self.spec.native_kernel_relative_path(), expected)
        self.assertEqual(check_build_tree.native_kernel_artifact(), expected)
        expected_image = platform_module.image_library_relative_path(platform_module.platform_key())
        self.assertEqual(self.spec.native_image_library_relative_path(), expected_image)
        self.assertEqual(check_build_tree.native_image_library_artifact(), expected_image)
        self.assertEqual(Path(expected_image).parent, Path(expected).parent)
        expected_agent = platform_module.mesh_agent_relative_path(platform_module.platform_key())
        self.assertEqual(self.spec.native_mesh_agent_relative_path(), expected_agent)
        self.assertEqual(check_build_tree.native_mesh_agent_artifact(), expected_agent)
        expected_netd = platform_module.netd_relative_path(platform_module.platform_key())
        self.assertEqual(self.spec.native_netd_relative_path(), expected_netd)
        self.assertEqual(check_build_tree.native_netd_artifact(), expected_netd)
        self.assertEqual(self.spec.native_wintun_relative_path(),
                         platform_module.wintun_relative_path(platform_module.platform_key()))
        self.assertEqual(check_build_tree.native_wintun_artifact(),
                         platform_module.wintun_relative_path(platform_module.platform_key()))


class WindowsVersionInfoTests(unittest.TestCase):
    """Windows 版本资源：属性页的字段齐全，版本号与 pyproject.toml 同源。"""

    def test_render_has_all_details_fields_and_language(self):
        spec = _spec_common()
        text = spec.render_windows_version_info('2.0.0')
        for field in ('CompanyName', 'FileDescription', 'FileVersion', 'InternalName',
                      'LegalCopyright', 'OriginalFilename', 'ProductName', 'ProductVersion'):
            self.assertIn(f"StringStruct('{field}'", text)
        self.assertIn("StringStruct('FileVersion', '2.0.0.0')", text)
        self.assertIn("StringStruct('ProductVersion', '2.0.0')", text)
        self.assertIn("StringStruct('FileDescription', '格子铺（Cubby）桌面应用')", text)
        self.assertIn("StringStruct('ProductName', '格子铺（Cubby）')", text)
        # 中文（简体，中国）+ Unicode 代码页 1200：详细信息里的"语言"才有内容。
        self.assertIn("'080404b0'", text)
        self.assertIn("[2052, 1200]", text)
        self.assertIn("filevers=(2, 0, 0, 0)", text)
        self.assertIn("prodvers=(2, 0, 0, 0)", text)

    def test_version_tuple_pads_and_truncates(self):
        spec = _spec_common()
        self.assertEqual(spec.windows_file_version('2.0.0'), (2, 0, 0, 0))
        self.assertEqual(spec.windows_file_version('1.4'), (1, 4, 0, 0))
        self.assertEqual(spec.windows_file_version('2.1.3.7'), (2, 1, 3, 7))
        with self.assertRaises(SystemExit):
            spec.windows_file_version('dev')

    def test_version_info_file_uses_pyproject_version(self):
        spec = _spec_common()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'pyproject.toml').write_text('[project]\nversion = "9.8.7"\n', encoding='utf-8')
            out = spec.windows_version_info(root)
            self.assertTrue(out.is_file())
            text = out.read_text(encoding='utf-8')
            self.assertIn("StringStruct('ProductVersion', '9.8.7')", text)
            self.assertIn("filevers=(9, 8, 7, 0)", text)

    def test_windows_spec_passes_version_resource(self):
        """PyInstaller 的 Windows 规格必须把生成的版本资源传给 EXE(version=...)。"""
        source = (PROJECT_ROOT / 'docs' / 'Releases' / 'cubby.spec').read_text(encoding='utf-8')
        self.assertIn('windows_version_info(PROJECT_ROOT)', source)
        self.assertIn('version=str(VERSION_INFO_FILE)', source)

    def test_network_binaries_embed_windows_version_details(self):
        """组网伴生进程与虚拟网络守护进程也必须带完整的 Windows 文件属性。"""
        cases = (
            ('agent/build.rs', 'cubby-mesh-agent', '格子铺（Cubby）组网伴生进程'),
            ('daemon/build.rs', 'cubby-netd', '格子铺（Cubby）虚拟网络守护进程'),
        )
        for relative, internal, description in cases:
            text = (PROJECT_ROOT / 'native' / 'net' / relative).read_text(encoding='utf-8')
            self.assertIn('CUBBY_APP_VERSION', text)
            self.assertIn('resource.set_language(0x0804)', text)
            for field in ('CompanyName', 'FileDescription', 'FileVersion', 'InternalName',
                          'LegalCopyright', 'OriginalFilename', 'ProductName', 'ProductVersion'):
                self.assertIn(f'resource.set("{field}"', text)
            self.assertIn(f'resource.set("FileDescription", "{description}")', text)
            self.assertIn(f'resource.set("InternalName", "{internal}")', text)
            self.assertIn(f'resource.set("OriginalFilename", "{internal}.exe")', text)
            self.assertIn('winresource::VersionInfo::FILEVERSION', text)
            self.assertIn('winresource::VersionInfo::PRODUCTVERSION', text)


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
