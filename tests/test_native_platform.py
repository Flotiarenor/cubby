"""`shell/backend/native_platform.py` 的平台键与原生二进制相对路径映射。

运行：
    python -m unittest tests.test_native_platform -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend import native_platform


class NativePlatformMappingTests(unittest.TestCase):
    def test_windows_paths(self):
        self.assertEqual(
            native_platform.mesh_agent_relative_path('windows-x86_64'),
            'native/bin/windows-x86_64/cubby-mesh-agent.exe',
        )
        self.assertEqual(
            native_platform.netd_relative_path('windows-x86_64'),
            'native/bin/windows-x86_64/cubby-netd.exe',
        )
        self.assertEqual(
            native_platform.wintun_relative_path('windows-x86_64'),
            'native/bin/windows-x86_64/wintun.dll',
        )

    def test_linux_paths_and_no_wintun(self):
        self.assertEqual(
            native_platform.mesh_agent_relative_path('linux-x86_64'),
            'native/bin/linux-x86_64/cubby-mesh-agent',
        )
        self.assertEqual(
            native_platform.netd_relative_path('linux-x86_64'),
            'native/bin/linux-x86_64/cubby-netd',
        )
        self.assertIsNone(native_platform.wintun_relative_path('linux-x86_64'))

    def test_all_relative_paths_share_the_platform_directory(self):
        for key in ('windows-x86_64', 'linux-x86_64'):
            with self.subTest(key=key):
                kernel = Path(native_platform.kernel_relative_path(key))
                for relative in (
                    native_platform.image_library_relative_path(key),
                    native_platform.mesh_agent_relative_path(key),
                    native_platform.netd_relative_path(key),
                ):
                    self.assertEqual(Path(relative).parent, kernel.parent)
                wintun = native_platform.wintun_relative_path(key)
                if wintun is not None:
                    self.assertEqual(Path(wintun).parent, kernel.parent)

    def test_unknown_key_raises(self):
        for getter in (
            native_platform.kernel_relative_path,
            native_platform.image_library_relative_path,
            native_platform.mesh_agent_relative_path,
            native_platform.netd_relative_path,
            native_platform.wintun_relative_path,
        ):
            with (
                self.subTest(getter=getter.__name__),
                self.assertRaises(native_platform.PlatformKeyError),
            ):
                getter('macos-arm64')

    def test_exports_include_network_paths(self):
        for name in (
            'mesh_agent_relative_path',
            'netd_relative_path',
            'wintun_relative_path',
        ):
            self.assertIn(name, native_platform.__all__)


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
