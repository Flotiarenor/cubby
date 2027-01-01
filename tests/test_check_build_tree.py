"""`tools/check_build_tree.py`（PyInstaller 产物校验）的判定逻辑。

为什么需要用例
--------------
产物校验是发布前的最后一道闸，它的判据写错不会让任何单测变红 —— 只有真正构建
出来的包才会暴露问题。这里用临时产物树把判据钉住：

1. 原生内核按平台键断言：Windows 期望 `cubby-kernel.exe` 存在即可；Linux 期望
   `cubby-kernel` 存在且带 POSIX 可执行位（少了 `chmod +x` 用户会报 Permission denied）；
2. 许可文件随安装树分发：产物 `licenses/` 只包含 `licenses/LICENSE`、`licenses/NOTICE`、
   `licenses/THIRD_PARTY_NOTICES.md` 与去重聚合的 `licenses/THIRD_PARTY_LICENSES.txt`
   且均非空，同时不得残留 `licenses/python/`、`licenses/rust/`、`licenses/wintun/` 散目录；
3. PYZ 禁用模块机制按模块边界判定（默认列表为空；显式传入拒绝名时生效）；
4. 既有断言（必需文件、web-only 启动器、禁止内容）不退化。

用例全部在临时产物树上构造，不依赖本机真实构建；`nt` / `posix` 分支通过平台名参数
注入，在同一台机器上都能覆盖。

运行：
    python -m unittest tests.test_check_build_tree -v
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools import check_build_tree
from tools.check_packaging import _spec_common


class BuildTreeGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.dist = self.root / 'Cubby'
        self.dist.mkdir()

        self._write('shell/frontend/dist/index.html', '<html></html>')
        self._write('shell/frontend/dist/shell/base.js', '// base\n')
        self._write('shell/frontend/dist/shell/toast.js', '// toast\n')
        self._write('res/icons/icons.svg', '<svg/>')
        self._write('plugins/media-player/manifest.json', '{}')
        self._write('plugins/media-player/backend/main.py', '# main\n')
        self._write('base_library.zip', b'PK')
        self._write('Cubby-Web.cmd', '@echo off\r\n')
        self._write('cubby-web.sh', '#!/bin/sh\n', executable=True)
        self._write(check_build_tree.native_kernel_artifact(), b'fake-kernel', executable=True)
        self._write(check_build_tree.native_image_library_artifact(), b'fake-image-lib')
        self._write(check_build_tree.native_mesh_agent_artifact(), b'fake-mesh-agent', executable=True)
        self._write(check_build_tree.native_netd_artifact(), b'fake-netd', executable=True)
        wintun_rel = check_build_tree.native_wintun_artifact()
        if wintun_rel is not None:
            self._write(wintun_rel, b'fake-wintun-dll')
        if os.name != 'nt':
            self._write('libpython3.15.so.1.0', b'fake-libpython')

    def _write(self, rel: str, content: str | bytes, executable: bool = False) -> Path:
        path = self.dist / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding='utf-8')
        if executable:
            try:
                path.chmod(0o755)
            except OSError:
                pass
        return path

    def _add_all_licenses(self) -> list[str]:
        paths = _spec_common().license_artifact_paths()
        for rel in paths:
            if not (self.dist / rel).is_file():
                self._write(rel, f'placeholder for {rel}\n')
        return paths

    def _run_main(self, *extra: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = check_build_tree.main(['check_build_tree.py', str(self.dist), *extra])
        return code, out.getvalue()

    # ---------- 整棵树：当前平台的正例 ----------

    def test_current_platform_artifact_passes(self):
        self._add_all_licenses()
        code, out = self._run_main()
        self.assertEqual(code, 0, out)
        self.assertIn('check_build_tree: OK', out)

    # ---------- 静态必需文件与 web-only 启动器 ----------

    def test_missing_static_required_file_is_reported(self):
        self._add_all_licenses()
        (self.dist / 'shell/frontend/dist/shell/toast.js').unlink()

        code, out = self._run_main()

        self.assertEqual(code, 1)
        self.assertIn('shell/frontend/dist/shell/toast.js', out)

    def test_required_files_honor_platform_launcher(self):
        errors: list = []
        check_build_tree.check_required_files(self.dist, errors, platform='nt')
        self.assertEqual(errors, [])
        check_build_tree.check_required_files(self.dist, errors, platform='posix')
        self.assertEqual(errors, [])

        (self.dist / 'Cubby-Web.cmd').unlink()
        errors = []
        check_build_tree.check_required_files(self.dist, errors, platform='nt')
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('Cubby-Web.cmd', errors[0])
        errors = []
        check_build_tree.check_required_files(self.dist, errors, platform='posix')
        self.assertEqual(errors, [])

        (self.dist / 'cubby-web.sh').unlink()
        errors = []
        check_build_tree.check_required_files(self.dist, errors, platform='posix')
        self.assertTrue(any('cubby-web.sh' in error for error in errors), errors)

    # ---------- 原生内核：nt / posix 两个分支 ----------

    def test_nt_branch_expects_exe_kernel_without_exec_bit(self):
        kernel_rel = 'native/bin/windows-x86_64/cubby-kernel.exe'
        self._write(kernel_rel, b'k')

        errors: list = []
        check_build_tree.check_native_kernel(self.dist, errors, platform='nt', kernel_rel=kernel_rel)
        self.assertEqual(errors, [])

        (self.dist / kernel_rel).unlink()
        errors = []
        check_build_tree.check_native_kernel(self.dist, errors, platform='nt', kernel_rel=kernel_rel)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('原生内核', errors[0])
        self.assertIn(kernel_rel, errors[0])

    def test_posix_branch_requires_kernel_exec_bit(self):
        kernel_rel = 'native/bin/linux-x86_64/cubby-kernel'
        self._write(kernel_rel, b'k', executable=True)

        errors: list = []
        check_build_tree.check_native_kernel(self.dist, errors, platform='posix', kernel_rel=kernel_rel)
        self.assertEqual(errors, [])

        with mock.patch.object(check_build_tree.os, 'access', return_value=False):
            errors = []
            check_build_tree.check_native_kernel(self.dist, errors, platform='posix', kernel_rel=kernel_rel)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('可执行位', errors[0])
        self.assertIn(kernel_rel, errors[0])

    @unittest.skipIf(os.name == 'nt', 'Windows 没有 POSIX 可执行位')
    def test_posix_kernel_without_exec_bit_real_chmod(self):
        kernel_rel = 'native/bin/linux-x86_64/cubby-kernel'
        path = self._write(kernel_rel, b'k')
        path.chmod(0o644)

        errors: list = []
        check_build_tree.check_native_kernel(self.dist, errors, platform='posix', kernel_rel=kernel_rel)

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('可执行位', errors[0])

    def test_native_kernel_path_uses_native_platform_mapping(self):
        platform_module = check_build_tree._native_platform_module()
        expected = platform_module.kernel_relative_path(platform_module.platform_key())

        self.assertEqual(check_build_tree.native_kernel_artifact(), expected)
        spec = _spec_common()
        self.assertEqual(spec.native_kernel_relative_path(), expected)
        self.assertEqual(spec.artifact_required_paths()[0], expected)
        expected_image = platform_module.image_library_relative_path(platform_module.platform_key())
        self.assertEqual(check_build_tree.native_image_library_artifact(), expected_image)
        self.assertEqual(spec.native_image_library_relative_path(), expected_image)
        self.assertIn(expected_image, spec.artifact_required_paths())
        self.assertEqual(Path(expected_image).parent, Path(expected).parent)

    def test_missing_native_kernel_is_reported_by_main(self):
        self._add_all_licenses()
        kernel_rel = check_build_tree.native_kernel_artifact()
        (self.dist / kernel_rel).unlink()

        code, out = self._run_main()

        self.assertEqual(code, 1)
        self.assertIn('原生内核', out)
        self.assertIn(kernel_rel, out)

    def test_missing_native_image_library_is_reported_by_main(self):
        self._add_all_licenses()
        image_rel = check_build_tree.native_image_library_artifact()
        (self.dist / image_rel).unlink()

        code, out = self._run_main()

        self.assertEqual(code, 1)
        self.assertIn('进程内图像库', out)
        self.assertIn(image_rel, out)

    # ---------- 原生网络二进制与 Windows wintun.dll ----------

    def test_nt_branch_expects_net_binaries_and_wintun(self):
        agent_rel = 'native/bin/windows-x86_64/cubby-mesh-agent.exe'
        netd_rel = 'native/bin/windows-x86_64/cubby-netd.exe'
        wintun_rel = 'native/bin/windows-x86_64/wintun.dll'
        self._write(agent_rel, b'agent')
        self._write(netd_rel, b'netd')
        self._write(wintun_rel, b'wintun')

        errors: list = []
        check_build_tree.check_native_net_binaries(
            self.dist, errors, platform='nt',
            mesh_agent_rel=agent_rel, netd_rel=netd_rel, wintun_rel=wintun_rel,
        )
        self.assertEqual(errors, [])

        (self.dist / agent_rel).unlink()
        errors = []
        check_build_tree.check_native_net_binaries(
            self.dist, errors, platform='nt',
            mesh_agent_rel=agent_rel, netd_rel=netd_rel, wintun_rel=wintun_rel,
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('cubby-mesh-agent', errors[0])
        self.assertIn(agent_rel, errors[0])

        (self.dist / netd_rel).unlink()
        errors = []
        check_build_tree.check_native_net_binaries(
            self.dist, errors, platform='nt',
            mesh_agent_rel=agent_rel, netd_rel=netd_rel, wintun_rel=wintun_rel,
        )
        self.assertTrue(any('cubby-netd' in error for error in errors), errors)

        (self.dist / wintun_rel).write_bytes(b'')
        errors = []
        check_build_tree.check_native_net_binaries(
            self.dist, errors, platform='nt',
            mesh_agent_rel=agent_rel, netd_rel=netd_rel, wintun_rel=wintun_rel,
        )
        self.assertTrue(any('wintun.dll' in error for error in errors), errors)

        (self.dist / wintun_rel).unlink()
        errors = []
        check_build_tree.check_native_net_binaries(
            self.dist, errors, platform='nt',
            mesh_agent_rel=agent_rel, netd_rel=netd_rel, wintun_rel=wintun_rel,
        )
        self.assertTrue(any('wintun.dll' in error for error in errors), errors)

    def test_posix_branch_requires_net_binary_exec_bits_without_wintun(self):
        agent_rel = 'native/bin/linux-x86_64/cubby-mesh-agent'
        netd_rel = 'native/bin/linux-x86_64/cubby-netd'
        self._write(agent_rel, b'agent', executable=True)
        self._write(netd_rel, b'netd', executable=True)

        errors: list = []
        check_build_tree.check_native_net_binaries(
            self.dist, errors, platform='posix',
            mesh_agent_rel=agent_rel, netd_rel=netd_rel,
        )
        self.assertEqual(errors, [])

        with mock.patch.object(check_build_tree.os, 'access', return_value=False):
            errors = []
            check_build_tree.check_native_net_binaries(
                self.dist, errors, platform='posix',
                mesh_agent_rel=agent_rel, netd_rel=netd_rel,
            )
        self.assertEqual(len(errors), 2, errors)
        self.assertTrue(all('可执行位' in error for error in errors), errors)
        self.assertTrue(any(agent_rel in error for error in errors), errors)
        self.assertTrue(any(netd_rel in error for error in errors), errors)

    def test_net_binary_paths_use_native_platform_mapping(self):
        platform_module = check_build_tree._native_platform_module()
        key = platform_module.platform_key()
        self.assertEqual(check_build_tree.native_mesh_agent_artifact(),
                         platform_module.mesh_agent_relative_path(key))
        self.assertEqual(check_build_tree.native_netd_artifact(),
                         platform_module.netd_relative_path(key))
        self.assertEqual(check_build_tree.native_wintun_artifact(),
                         platform_module.wintun_relative_path(key))

    def test_missing_mesh_agent_and_netd_are_reported_by_main(self):
        self._add_all_licenses()
        agent_rel = check_build_tree.native_mesh_agent_artifact()
        (self.dist / agent_rel).unlink()

        code, out = self._run_main()
        self.assertEqual(code, 1)
        self.assertIn('cubby-mesh-agent', out)
        self.assertIn(agent_rel, out)

        self._write(agent_rel, b'fake-mesh-agent', executable=True)
        netd_rel = check_build_tree.native_netd_artifact()
        (self.dist / netd_rel).unlink()
        code, out = self._run_main()
        self.assertEqual(code, 1)
        self.assertIn('cubby-netd', out)
        self.assertIn(netd_rel, out)

    @unittest.skipIf(os.name != 'nt', 'Windows 产物才要求 wintun.dll')
    def test_missing_wintun_is_reported_by_main_on_windows(self):
        self._add_all_licenses()
        wintun_rel = check_build_tree.native_wintun_artifact()
        self.assertIsNotNone(wintun_rel)
        (self.dist / str(wintun_rel)).unlink()

        code, out = self._run_main()
        self.assertEqual(code, 1)
        self.assertIn('wintun.dll', out)

    def test_native_image_library_verify_abi_checks_version_and_errors(self):
        image_rel = check_build_tree.native_image_library_artifact()

        fake_lib = mock.MagicMock()
        fake_lib.cubby_image_abi_version.return_value = 1
        with mock.patch.object(check_build_tree.ctypes, 'CDLL', return_value=fake_lib) as cdll:
            errors: list = []
            check_build_tree.check_native_image_library(self.dist, errors, verify_abi=True)
        cdll.assert_called_once_with(str(self.dist / image_rel))
        self.assertEqual(errors, [])

        fake_lib.cubby_image_abi_version.return_value = 2
        with mock.patch.object(check_build_tree.ctypes, 'CDLL', return_value=fake_lib):
            errors = []
            check_build_tree.check_native_image_library(self.dist, errors, verify_abi=True)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('ABI 版本不匹配', errors[0])

        with mock.patch.object(check_build_tree.ctypes, 'CDLL', side_effect=OSError('bad elf')):
            errors = []
            check_build_tree.check_native_image_library(self.dist, errors, verify_abi=True)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('加载失败', errors[0])

        other_plat = 'posix' if os.name == 'nt' else 'nt'
        with mock.patch.object(check_build_tree.ctypes, 'CDLL') as cdll:
            errors = []
            check_build_tree.check_native_image_library(
                self.dist, errors, platform=other_plat, verify_abi=True,
            )
        cdll.assert_not_called()
        self.assertEqual(errors, [])

    # ---------- 许可声明与许可文本 ----------

    def test_missing_and_empty_license_files_are_reported(self):
        paths = self._add_all_licenses()
        self.assertEqual(
            sorted(paths),
            sorted([
                'licenses/LICENSE',
                'licenses/NOTICE',
                'licenses/THIRD_PARTY_NOTICES.md',
                'licenses/THIRD_PARTY_LICENSES.txt',
            ]),
            '许可契约应只列出发布包分发的 4 个文件',
        )
        expected_keywords = {
            'licenses/LICENSE': '项目自身许可正文',
            'licenses/NOTICE': '项目版权声明',
            'licenses/THIRD_PARTY_NOTICES.md': '第三方许可声明',
            'licenses/THIRD_PARTY_LICENSES.txt': '第三方许可聚合全文',
        }
        for rel, keyword in expected_keywords.items():
            victim = self.dist / rel
            original = victim.read_bytes()
            with self.subTest(rel=rel, state='missing'):
                victim.unlink()
                errors: list = []
                check_build_tree.check_licenses(self.dist, errors)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(rel, errors[0])
                self.assertIn(keyword, errors[0])
                victim.write_bytes(original)
            with self.subTest(rel=rel, state='empty'):
                victim.write_bytes(b'')
                errors = []
                check_build_tree.check_licenses(self.dist, errors)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(rel, errors[0])
                self.assertIn('为空', errors[0])
                victim.write_bytes(original)

    def test_missing_project_license_and_notice_are_reported(self):
        paths = self._add_all_licenses()
        for rel, keyword in (('licenses/LICENSE', '项目自身许可正文'),
                             ('licenses/NOTICE', '项目版权声明')):
            with self.subTest(rel=rel):
                self.assertIn(rel, paths)
                victim = self.dist / rel
                self.assertTrue(victim.is_file(), rel)
                original = victim.read_bytes()
                victim.unlink()
                errors: list = []
                check_build_tree.check_licenses(self.dist, errors)
                self.assertTrue(any(keyword in e and rel in e for e in errors), errors)
                victim.write_bytes(original)

    def test_scattered_license_directories_are_reported(self):
        self._add_all_licenses()
        self._write('licenses/python/demo-1.0/LICENSE', 'MIT\n')
        self._write('licenses/rust/demo-0.1/LICENSE-MIT', 'MIT\n')
        self._write('licenses/wintun/LICENSE.txt', 'Wintun\n')

        errors: list = []
        check_build_tree.check_licenses(self.dist, errors)
        for prefix in ('licenses/python', 'licenses/rust', 'licenses/wintun'):
            with self.subTest(prefix=prefix):
                self.assertTrue(
                    any(prefix in error and '零散' in error for error in errors),
                    errors,
                )

        code, out = self._run_main()
        self.assertEqual(code, 1)
        self.assertIn('零散', out)
        self.assertIn('licenses/python', out)

    def test_injected_license_contract_path_missing_is_reported(self):
        self._write('licenses/THIRD_PARTY_NOTICES.md', '# notices\n')

        errors: list = []
        check_build_tree.check_licenses(
            self.dist, errors,
            license_paths=['licenses/THIRD_PARTY_NOTICES.md', 'licenses/native/demo/LICENSE'])

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('licenses/native/demo/LICENSE', errors[0])

    # ---------- 既有禁止内容断言保留 ----------

    def test_forbidden_content_is_still_reported(self):
        self._add_all_licenses()
        self._write('data/secret.json', '{}')
        self._write('__pycache__/main.cpython-315.pyc', b'\x00')
        self._write('requirements.lock.txt', 'flask==3\n')

        code, out = self._run_main()

        self.assertEqual(code, 1)
        self.assertIn('用户数据', out)
        self.assertIn('字节码', out)
        self.assertIn('构建期审计文件', out)

    @unittest.skipIf(os.name == 'nt', 'Windows 没有 POSIX 可执行位')
    def test_posix_launcher_without_exec_bit_is_reported(self):
        self._add_all_licenses()
        (self.dist / 'cubby-web.sh').chmod(0o644)

        code, out = self._run_main()

        self.assertEqual(code, 1)
        self.assertIn('cubby-web.sh', out)
        self.assertIn('可执行位', out)

    # ---------- --expect-exe 行为不变 ----------

    def test_expect_exe_missing_is_reported(self):
        self._add_all_licenses()

        code, out = self._run_main('--expect-exe', 'Cubby.exe')

        self.assertEqual(code, 1)
        self.assertIn('产物缺少可执行文件: Cubby.exe', out)

    # ---------- PYZ 禁用模块机制 ----------

    def test_forbidden_pyz_modules_match_module_boundary(self):
        modules = {
            'not_allowed', 'not_allowed.sub', 'not_allowed.sub.deep',
            'not_allowed_helper', 'not_allowedx.foo', 'json',
        }

        self.assertEqual(
            check_build_tree.forbidden_pyz_modules(modules, ['not_allowed']),
            ['not_allowed', 'not_allowed.sub', 'not_allowed.sub.deep'],
        )
        self.assertEqual(check_build_tree.forbidden_pyz_modules(modules, ['not_allowed_helper']),
                         ['not_allowed_helper'])
        self.assertEqual(check_build_tree.forbidden_pyz_modules(modules, []), [])
        self.assertEqual(check_build_tree.forbidden_pyz_modules(modules), [])
        self.assertEqual(tuple(check_build_tree.PYZ_FORBIDDEN_MODULES), ('PIL',),
                         'Pillow 已从运行时移除，必须默认禁用 PIL 模块')
        self.assertEqual(
            check_build_tree.forbidden_pyz_modules({'PIL', 'PIL.Image', 'PIL_helper', 'json'}),
            ['PIL', 'PIL.Image'],
        )

    def test_pyz_forbidden_check_does_not_parse_when_list_empty(self):
        errors: list = []
        with mock.patch.object(check_build_tree, '_pyz_module_names') as pyz:
            check_build_tree.check_pyz_forbidden_modules(Path('Cubby.exe'), errors, banned=())

        pyz.assert_not_called()
        self.assertEqual(errors, [])

    def test_default_pyz_forbidden_check_reports_pillow(self):
        errors: list = []
        with mock.patch.object(check_build_tree, '_pyz_module_names',
                               return_value={'PIL', 'PIL.Image', 'json'}):
            check_build_tree.check_pyz_forbidden_modules(Path('Cubby.exe'), errors)
        self.assertEqual(len(errors), 2, errors)
        self.assertTrue(all('PIL' in error for error in errors), errors)

    def test_forbidden_pillow_files_in_build_tree(self):
        self._add_all_licenses()
        self._write('PIL/_imaging.cp313-win_amd64.pyd', b'x')
        self._write('_imaging.cp313-win_amd64.pyd', b'x')
        self._write('other/keep.txt', b'ok')
        errors: list = []
        check_build_tree.check_forbidden_pillow_files(self.dist, errors)
        self.assertEqual(len(errors), 3, errors)
        self.assertTrue(any(error.endswith('PIL（运行时图像只允许 Rust C ABI，Pillow 仅开发/测试依赖）')
                            for error in errors), errors)
        self.assertTrue(any('PIL/_imaging' in error for error in errors), errors)
        self.assertTrue(any('_imaging.cp313' in error for error in errors), errors)

        code, out = self._run_main()
        self.assertEqual(code, 1)
        self.assertIn('Pillow 运行时文件', out)

    def test_pyz_forbidden_check_reports_hits_and_ignores_boundary_misses(self):
        errors: list = []
        with mock.patch.object(check_build_tree, '_pyz_module_names',
                               return_value={'not_allowed.sub', 'not_allowed',
                                             'not_allowed_helper', 'json'}):
            check_build_tree.check_pyz_forbidden_modules(Path('Cubby.exe'), errors, banned=('not_allowed',))

        self.assertEqual(len(errors), 2, errors)
        self.assertTrue(any('not_allowed.sub' in e for e in errors), errors)
        self.assertTrue(any('禁用模块' in e for e in errors), errors)
        self.assertFalse(any('not_allowed_helper' in e for e in errors), errors)

        errors = []
        with mock.patch.object(check_build_tree, '_pyz_module_names', return_value={'json'}):
            check_build_tree.check_pyz_forbidden_modules(Path('Cubby.exe'), errors, banned=('not_allowed',))
        self.assertEqual(errors, [])

    def test_pyz_forbidden_check_reports_parse_failure(self):
        errors: list = []
        with mock.patch.object(check_build_tree, '_pyz_module_names', side_effect=RuntimeError('boom')):
            check_build_tree.check_pyz_forbidden_modules(Path('Cubby.exe'), errors, banned=('not_allowed',))

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('PYZ', errors[0])


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
