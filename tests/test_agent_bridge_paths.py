"""`shell/groupmesh/agent_bridge.py` 的原生网络二进制定位（含冻结态路径）。

运行：
    python -m unittest tests.test_agent_bridge_paths -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend import native_platform
from shell.groupmesh import agent_bridge


class AgentBridgePathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fake')
        return path

    def test_dev_paths_use_native_platform_directory(self):
        key = native_platform.platform_key()
        repo = self.root / 'repo'
        fake_file = repo / 'shell' / 'groupmesh' / 'agent_bridge.py'
        agent = self._write(repo / native_platform.mesh_agent_relative_path(key))
        netd = self._write(repo / native_platform.netd_relative_path(key))
        with mock.patch.object(agent_bridge, '__file__', str(fake_file)):
            self.assertEqual(agent_bridge.find_agent_binary(), agent.resolve())
            self.assertEqual(agent_bridge.find_netd_binary(), netd.resolve())

    def test_frozen_lookup_checks_meipass_and_executable_directory(self):
        key = native_platform.platform_key()
        meipass = self.root / 'meipass'
        install = self.root / 'install'
        agent = self._write(meipass / native_platform.mesh_agent_relative_path(key))
        netd = self._write(install / native_platform.netd_relative_path(key))
        with mock.patch.object(agent_bridge.sys, 'frozen', True, create=True), \
             mock.patch.object(agent_bridge.sys, '_MEIPASS', str(meipass), create=True), \
             mock.patch.object(agent_bridge.sys, 'executable', str(install / 'Cubby.exe')):
            self.assertEqual(agent_bridge.find_agent_binary(), agent.resolve())
            self.assertEqual(agent_bridge.find_netd_binary(), netd.resolve())

    def test_frozen_wintun_lookup_uses_native_platform_mapping(self):
        meipass = self.root / 'meipass'
        wintun = self._write(meipass / 'native/bin/windows-x86_64/wintun.dll')
        with mock.patch.object(agent_bridge.sys, 'frozen', True, create=True), \
             mock.patch.object(agent_bridge.sys, '_MEIPASS', str(meipass), create=True), \
             mock.patch.object(agent_bridge.sys, 'executable', str(self.root / 'Cubby.exe')), \
             mock.patch.object(native_platform, 'platform_key', return_value='windows-x86_64'):
            self.assertEqual(agent_bridge.find_wintun_dll(), wintun.resolve())

    def test_wintun_falls_back_to_netd_directory_and_is_none_on_linux(self):
        netd = self._write(self.root / 'net' / 'cubby-netd.exe')
        wintun = self._write(self.root / 'net' / 'wintun.dll')
        with mock.patch.object(native_platform, 'platform_key', return_value='windows-x86_64'):
            self.assertEqual(agent_bridge.find_wintun_dll(netd), wintun)

        with mock.patch.object(native_platform, 'platform_key', return_value='linux-x86_64'):
            self.assertIsNone(agent_bridge.find_wintun_dll(netd))
            repo = self.root / 'repo'
            fake_file = repo / 'shell' / 'groupmesh' / 'agent_bridge.py'
            self._write(repo / 'native/bin/windows-x86_64/wintun.dll')
            with mock.patch.object(agent_bridge, '__file__', str(fake_file)):
                self.assertIsNone(agent_bridge.find_wintun_dll())

    def test_agent_env_override_wins(self):
        binary = self._write(self.root / 'custom-agent')
        with mock.patch.dict(os.environ, {'CUBBY_MESH_AGENT_BIN': str(binary)}):
            self.assertEqual(agent_bridge.find_agent_binary(), binary)


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
