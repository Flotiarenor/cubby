"""原子字节写工具：唯一临时文件、原子替换、失败清理与目标权限保留/umask 语义。"""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend.atomic_write import atomic_write_bytes


class AtomicWriteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_creates_parents_writes_bytes_and_leaves_no_temp(self):
        target = self.dir / 'nested' / 'out.bin'
        atomic_write_bytes(target, b'payload')
        self.assertEqual(target.read_bytes(), b'payload')
        self.assertEqual([p.name for p in target.parent.iterdir()], ['out.bin'])

    def test_replace_failure_keeps_old_target_and_cleans_temporary_file(self):
        target = self.dir / 'out.bin'
        target.write_bytes(b'old')
        with mock.patch('shell.backend.atomic_write.os.replace',
                        side_effect=OSError('disk full')), self.assertRaises(OSError):
            atomic_write_bytes(target, b'new')
        self.assertEqual(target.read_bytes(), b'old')
        self.assertEqual([p.name for p in self.dir.iterdir()], ['out.bin'])

    @unittest.skipIf(os.name == 'nt', 'Windows 无 POSIX mode bit 语义')
    def test_new_file_permissions_follow_umask(self):
        old_mask = os.umask(0o027)
        try:
            target = self.dir / 'new.bin'
            atomic_write_bytes(target, b'x')
        finally:
            os.umask(old_mask)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)

    @unittest.skipIf(os.name == 'nt', 'Windows 无 POSIX mode bit 语义')
    def test_existing_target_mode_is_preserved(self):
        target = self.dir / 'existing.bin'
        target.write_bytes(b'old')
        target.chmod(0o640)
        atomic_write_bytes(target, b'new')
        self.assertEqual(target.read_bytes(), b'new')
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)

    @unittest.skipUnless(os.name == 'nt', 'Windows 只读属性才会阻止删除临时文件')
    def test_readonly_target_replace_failure_keeps_target_and_cleans_readonly_temp(self):
        target = self.dir / 'ro.bin'
        target.write_bytes(b'old')
        target.chmod(stat.S_IREAD)
        try:
            with self.assertRaises(PermissionError):
                # os.replace 在 Windows 上无法覆盖带只读属性的目标；继承权限的只读临时文件也要清理。
                atomic_write_bytes(target, b'new')
            self.assertEqual(target.read_bytes(), b'old')
            self.assertEqual([p.name for p in self.dir.iterdir()], ['ro.bin'])
        finally:
            target.chmod(stat.S_IREAD | stat.S_IWRITE)

    def test_concurrent_same_target_never_leaves_partial_or_temp_files(self):
        target = self.dir / 'shared.bin'
        payloads = [bytes([index]) * (4096 + index) for index in range(24)]

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda data: atomic_write_bytes(target, data), payloads))

        self.assertIn(target.read_bytes(), payloads)
        self.assertEqual([p.name for p in self.dir.iterdir()], ['shared.bin'])


if __name__ == '__main__':
    unittest.main()
