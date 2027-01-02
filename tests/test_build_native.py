"""`tools/build_native.py` 构建原生网络二进制与 `--check` 的判定逻辑。

运行：
    python -m unittest tests.test_build_native -v
"""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend import native_platform
from tools import build_native


class BuildNativeNetworkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _completed(self, returncode: int = 0, stdout: str = '') -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr='')

    def test_resolve_network_targets_uses_native_platform_mapping(self):
        key = native_platform.platform_key()
        self.assertEqual(
            build_native._resolve_network_targets(key),
            (
                native_platform.mesh_agent_relative_path(key),
                native_platform.netd_relative_path(key),
                native_platform.wintun_relative_path(key),
            ),
        )

    def test_cargo_build_net_uses_net_workspace_and_bin_targets(self):
        completed = mock.MagicMock(returncode=0)
        with mock.patch.object(build_native, 'NATIVE_NET_DIR', self.root / 'net'), \
             mock.patch.object(build_native.shutil, 'which', return_value='cargo'), \
             mock.patch.object(build_native, 'app_version', return_value='9.8.7'), \
             mock.patch.object(build_native.subprocess, 'run', return_value=completed) as run, \
             contextlib.redirect_stdout(io.StringIO()):
            code = build_native._cargo_build_net()
        self.assertEqual(code, 0)
        args, kwargs = run.call_args
        self.assertEqual(
            args[0],
            ['cargo', 'build', '--release', '--locked', '--bin', 'cubby-netd',
             '--bin', 'cubby-mesh-agent'],
        )
        self.assertEqual(kwargs['cwd'], self.root / 'net')
        self.assertEqual(kwargs['env']['CUBBY_APP_VERSION'], '9.8.7')

    def test_cargo_build_net_reports_missing_cargo_and_failure(self):
        with mock.patch.object(build_native.shutil, 'which', return_value=None), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(build_native._cargo_build_net(), 1)
        self.assertIn('cargo', err.getvalue())

        completed = mock.MagicMock(returncode=7)
        with mock.patch.object(build_native, 'NATIVE_NET_DIR', self.root / 'net'), \
             mock.patch.object(build_native.shutil, 'which', return_value='cargo'), \
             mock.patch.object(build_native.subprocess, 'run', return_value=completed), \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(build_native._cargo_build_net(), 7)
        self.assertIn('7', err.getvalue())

    def test_check_net_binary_checks_existence_and_version_exit_code(self):
        missing = self.root / 'missing-agent'
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(build_native._check_net_binary(missing, 'native/bin/x/cubby-mesh-agent'), 1)
        self.assertIn('不存在', err.getvalue())

        binary = self.root / 'agent'
        binary.write_bytes(b'fake')
        completed = self._completed(0, 'cubby-mesh-agent 0.1.0 (protocol 1, windows-x86_64)\n')
        with mock.patch.object(build_native.subprocess, 'run', return_value=completed) as run, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(build_native._check_net_binary(binary, 'native/bin/x/cubby-mesh-agent'), 0)
        self.assertEqual(run.call_args[0][0], [str(binary), '--version'])
        self.assertIn('OK', out.getvalue())

        failed = self._completed(2, '')
        with mock.patch.object(build_native.subprocess, 'run', return_value=failed), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(build_native._check_net_binary(binary, 'native/bin/x/cubby-netd'), 1)
        self.assertIn('退出码 2', err.getvalue())

        with mock.patch.object(build_native.subprocess, 'run', side_effect=OSError('boom')), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(build_native._check_net_binary(binary, 'native/bin/x/cubby-netd'), 1)
        self.assertIn('无法运行', err.getvalue())

    def test_check_wintun_requires_non_empty_file(self):
        wintun = self.root / 'wintun.dll'
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(build_native._check_wintun(wintun, 'native/bin/x/wintun.dll'), 1)
        self.assertIn('wintun.dll', err.getvalue())

        wintun.write_bytes(b'')
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(build_native._check_wintun(wintun, 'native/bin/x/wintun.dll'), 1)
        self.assertIn('为空', err.getvalue())

        wintun.write_bytes(b'MZ...')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(build_native._check_wintun(wintun, 'native/bin/x/wintun.dll'), 0)
        self.assertIn('OK', out.getvalue())

    def test_check_mode_runs_network_checks_and_wintun_only_on_windows(self):
        target = ('windows-x86_64', 'native/bin/windows-x86_64/cubby-kernel.exe',
                  'native/bin/windows-x86_64/cubby_image_ffi.dll')
        network = ('native/bin/windows-x86_64/cubby-mesh-agent.exe',
                   'native/bin/windows-x86_64/cubby-netd.exe',
                   'native/bin/windows-x86_64/wintun.dll')
        with mock.patch.object(build_native, '_resolve_target', return_value=target), \
             mock.patch.object(build_native, '_resolve_network_targets', return_value=network), \
             mock.patch.object(build_native, '_check', return_value=0) as kernel_check, \
             mock.patch.object(build_native, '_check_image_library', return_value=0) as image_check, \
             mock.patch.object(build_native, '_check_net_binary', return_value=0) as net_check, \
             mock.patch.object(build_native, '_check_wintun', return_value=0) as wintun_check:
            self.assertEqual(build_native.main(['--check']), 0)
        self.assertEqual(kernel_check.call_count, 1)
        self.assertEqual(image_check.call_count, 1)
        self.assertEqual(net_check.call_count, 2)
        self.assertEqual(wintun_check.call_count, 1)

        linux_network = ('native/bin/linux-x86_64/cubby-mesh-agent',
                         'native/bin/linux-x86_64/cubby-netd', None)
        with mock.patch.object(build_native, '_resolve_target', return_value=target), \
             mock.patch.object(build_native, '_resolve_network_targets', return_value=linux_network), \
             mock.patch.object(build_native, '_check', return_value=0), \
             mock.patch.object(build_native, '_check_image_library', return_value=0), \
             mock.patch.object(build_native, '_check_net_binary', return_value=1), \
             mock.patch.object(build_native, '_check_wintun', return_value=0) as wintun_check:
            self.assertEqual(build_native.main(['--check']), 1)
        wintun_check.assert_not_called()

    def test_build_mode_copies_all_binaries_with_copy2(self):
        target = ('linux-x86_64', 'native/bin/linux-x86_64/cubby-kernel',
                  'native/bin/linux-x86_64/libcubby_image_ffi.so')
        network = ('native/bin/linux-x86_64/cubby-mesh-agent',
                   'native/bin/linux-x86_64/cubby-netd', None)
        project = self.root / 'project'
        native = project / 'native'
        net = native / 'net'
        release = native / 'target' / 'release'
        net_release = net / 'target' / 'release'
        release.mkdir(parents=True)
        net_release.mkdir(parents=True)
        for path in (
            release / 'cubby-kernel',
            release / 'libcubby_image_ffi.so',
            net_release / 'cubby-mesh-agent',
            net_release / 'cubby-netd',
        ):
            path.write_bytes(b'payload')

        with mock.patch.object(build_native, 'PROJECT_ROOT', project), \
             mock.patch.object(build_native, 'NATIVE_DIR', native), \
             mock.patch.object(build_native, 'NATIVE_NET_DIR', net), \
             mock.patch.object(build_native, '_resolve_target', return_value=target), \
             mock.patch.object(build_native, '_resolve_network_targets', return_value=network), \
             mock.patch.object(build_native, '_cargo_build', return_value=0) as build_core, \
             mock.patch.object(build_native, '_cargo_build_net', return_value=0) as build_net, \
             mock.patch.object(build_native.shutil, 'copy2', wraps=build_native.shutil.copy2) as copy2, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(build_native.main([]), 0)

        build_core.assert_called_once_with()
        build_net.assert_called_once_with()
        self.assertEqual(copy2.call_count, 4)
        for rel in (
            'native/bin/linux-x86_64/cubby-kernel',
            'native/bin/linux-x86_64/libcubby_image_ffi.so',
            'native/bin/linux-x86_64/cubby-mesh-agent',
            'native/bin/linux-x86_64/cubby-netd',
        ):
            self.assertEqual((project / rel).read_bytes(), b'payload', rel)

    def test_build_mode_copies_wintun_on_windows_and_fails_when_missing(self):
        target = ('windows-x86_64', 'native/bin/windows-x86_64/cubby-kernel.exe',
                  'native/bin/windows-x86_64/cubby_image_ffi.dll')
        network = ('native/bin/windows-x86_64/cubby-mesh-agent.exe',
                   'native/bin/windows-x86_64/cubby-netd.exe',
                   'native/bin/windows-x86_64/wintun.dll')
        project = self.root / 'win_project'
        native = project / 'native'
        net = native / 'net'
        release = native / 'target' / 'release'
        net_release = net / 'target' / 'release'
        release.mkdir(parents=True)
        net_release.mkdir(parents=True)
        for path in (
            release / 'cubby-kernel.exe',
            release / 'cubby_image_ffi.dll',
            net_release / 'cubby-mesh-agent.exe',
            net_release / 'cubby-netd.exe',
        ):
            path.write_bytes(b'payload')
        wintun_src = self.root / 'vendor' / 'amd64.dll'
        wintun_src.parent.mkdir(parents=True)
        wintun_src.write_bytes(b'WINTUN')

        with mock.patch.object(build_native, 'PROJECT_ROOT', project), \
             mock.patch.object(build_native, 'NATIVE_DIR', native), \
             mock.patch.object(build_native, 'NATIVE_NET_DIR', net), \
             mock.patch.object(build_native, '_resolve_target', return_value=target), \
             mock.patch.object(build_native, '_resolve_network_targets', return_value=network), \
             mock.patch.object(build_native, '_cargo_build', return_value=0), \
             mock.patch.object(build_native, '_cargo_build_net', return_value=0), \
             mock.patch.object(build_native, '_locate_wintun_source', return_value=wintun_src), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(build_native.main([]), 0)
        self.assertEqual((project / 'native/bin/windows-x86_64/wintun.dll').read_bytes(), b'WINTUN')

        with mock.patch.object(build_native, 'PROJECT_ROOT', project), \
             mock.patch.object(build_native, 'NATIVE_DIR', native), \
             mock.patch.object(build_native, 'NATIVE_NET_DIR', net), \
             mock.patch.object(build_native, '_resolve_target', return_value=target), \
             mock.patch.object(build_native, '_resolve_network_targets', return_value=network), \
             mock.patch.object(build_native, '_cargo_build', return_value=0), \
             mock.patch.object(build_native, '_cargo_build_net', return_value=0), \
             mock.patch.object(build_native, '_locate_wintun_source', return_value=None), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(build_native.main([]), 1)


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
