"""取回落盘与共享项内子文件夹镜像的进程内回归。

覆盖两件事：
1. `download_remote` 的暂存文件必须放在目标文件所在目录，`os.replace` 只在同一
   文件系统/卷内成立；Windows 跨盘符（WinError 17）与 Linux 跨挂载点（EXDEV）
   都曾因为暂存落在数据根的 `.cache/staging/downloads` 而失败。
2. `mirror_share(path=...)` 只取共享项内的所选子文件夹，并把所选前缀从落地
   路径里去掉：本地落地目录对应的就是那个远端文件夹本身。

运行：
    venv/Scripts/python -m unittest tests.test_group_mesh_file_plane_download -v
"""

from __future__ import annotations

import base64
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import ClassVar
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.groupmesh.agent_bridge import MeshError
from shell.groupmesh.file_plane import SpaceFilePlane, normalize_rel_path

PEER_KEY = base64.b64encode(bytes(range(32))).decode('ascii')
LOCAL_KEY = base64.b64encode(bytes(range(32, 64))).decode('ascii')
MTIME_NS = 1_577_836_800_000_000_000


class _FakeStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.account_dir = root / 'account'
        self.legacy_identity_dir = root / 'identity'

    def space_dir(self, space_id: str) -> Path:
        path = self.root / 'spaces' / space_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def list_space_ids(self) -> list[str]:
        return []

    def load_space_snapshot(self, space_id: str) -> dict:
        return {
            'effective_roster': {
                'members': [{
                    'name': 'peer',
                    'account_pub': 'acct-peer',
                    'devices': [{
                        'device_key': PEER_KEY,
                        'device_name': 'peer-dev',
                        'vip': '100.64.0.2',
                    }],
                }],
            },
        }

    def load_registrations(self, space_id: str) -> dict:
        return {
            PEER_KEY: {
                'endpoints': [['127.0.0.1', 19443]],
                'share_epoch': 1,
            },
        }


class _FakeAgent:
    """实现下载/镜像路径会调到的两个 RPC；响应形状与 `cubby-mesh-agent` 一致。"""

    FILES: ClassVar[dict[str, bytes]] = {
        'a.jpg': b'AAA',
        'sub/b.jpg': b'BBBB',
        'other/c.jpg': b'C',
    }

    def call_json(self, method: str) -> dict:
        if method == 'crypto.get_public_identity':
            return {'device_key': LOCAL_KEY}
        raise AssertionError(f'unexpected call_json: {method}')

    def _dirs(self) -> list[str]:
        dirs: set[str] = set()
        for rel in self.FILES:
            parts = rel.split('/')
            for i in range(1, len(parts)):
                dirs.add('/'.join(parts[:i]))
        return sorted(dirs)

    def call(self, method: str, body: dict, payload: bytes = b'') -> tuple[dict, bytes]:
        if method != 'net.rpc_call':
            raise AssertionError(f'unexpected call: {method}')
        op = str(body.get('op') or '')
        params = body.get('params') or {}
        if op == 'file.list_dir':
            base = normalize_rel_path(params.get('path'))
            dirs = self._dirs()
            if base and base not in dirs:
                return {'response': {'success': False, 'code': 'not_found', 'error': '目标不是目录'}}, b''
            entries = []
            for d in dirs:
                if (d.rsplit('/', 1)[0] if '/' in d else '') == base:
                    entries.append({'name': d.rsplit('/', 1)[-1], 'path': d, 'is_dir': True,
                                    'size': 0, 'mtime_ns': 0})
            for rel, data in self.FILES.items():
                parent = rel.rsplit('/', 1)[0] if '/' in rel else ''
                if parent == base:
                    entries.append({'name': rel.rsplit('/', 1)[-1], 'path': rel, 'is_dir': False,
                                    'size': len(data), 'mtime_ns': MTIME_NS})
            return {'response': {'success': True, 'path': base, 'entries': entries}}, b''
        if op == 'file.walk_stream':
            base = normalize_rel_path(params.get('path'))
            entries = []
            for d in self._dirs():
                if base and not d.startswith(base + '/'):
                    continue
                entries.append({'path': d, 'is_dir': True, 'size': 0, 'mtime_ns': 0})
            for rel, data in self.FILES.items():
                if base and not rel.startswith(base + '/'):
                    continue
                entries.append({'path': rel, 'is_dir': False, 'size': len(data), 'mtime_ns': MTIME_NS})
            return {'response': {'success': True, 'path': base, 'entries': entries, 'truncated': False}}, b''
        if op == 'file.read_stream':
            rel = normalize_rel_path(params.get('path'))
            data = self.FILES.get(rel)
            if data is None:
                return {'response': {'success': False, 'code': 'not_found', 'error': '文件不存在'}}, b''
            offset = max(0, int(params.get('offset') or 0))
            length = int(params.get('length') or 262144)
            chunk = data[offset:offset + length]
            eof = offset + len(chunk) >= len(data)
            return {'response': {'success': True, 'size': len(data), 'mtime_ns': MTIME_NS,
                                 'eof': eof, 'offset': offset}}, chunk
        raise AssertionError(f'unexpected file op: {op}')


class DownloadStagingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='cubby-gm-dl-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.store = _FakeStore(self.tmp / 'mesh')
        self.files = SpaceFilePlane(self.store, _FakeAgent(), self.tmp / 'appdata')
        self.space_id = 'space1'

    def test_download_stages_beside_target_and_replaces_in_same_directory(self) -> None:
        dest_root = self.tmp / 'out'
        calls: list[tuple[Path, Path]] = []
        real_replace = os.replace

        def spy(src, dst):
            calls.append((Path(src), Path(dst)))
            return real_replace(src, dst)

        with mock.patch('shell.groupmesh.file_plane.os.replace', side_effect=spy):
            result = self.files.download_remote(
                self.space_id, PEER_KEY, 'album', 'a.jpg', dest_override=dest_root,
            )
        self.assertTrue(result['success'], result)
        self.assertEqual(len(calls), 1, f'只应有一次落盘重命名: {calls}')
        src, dst = calls[0]
        self.assertEqual(dst, (dest_root / 'a.jpg').resolve())
        self.assertEqual(src.parent, dst.parent, '暂存文件必须与目标文件同目录（同一文件系统）')
        self.assertTrue(src.name.endswith('.part'))
        self.assertEqual((dest_root / 'a.jpg').read_bytes(), b'AAA')
        self.assertEqual(list(dest_root.glob('*.part')), [])
        self.assertEqual(list((self.store.space_dir(self.space_id) / '.cache').rglob('*.part')), [])

    @unittest.skipUnless(
        os.name == 'posix' and Path('/dev/shm').is_dir()
        and os.access('/dev/shm', os.W_OK),
        '需要 Linux /dev/shm 这样的独立挂载点',
    )
    def test_download_works_when_target_is_on_another_filesystem(self) -> None:
        shm_root = Path('/dev/shm') / f'cubby-mirror-probe-{uuid.uuid4().hex[:8]}'
        if os.stat(shm_root.parent).st_dev == os.stat(self.tmp).st_dev:
            self.skipTest('/dev/shm 与临时目录在同一文件系统')
        shm_root.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, shm_root, ignore_errors=True)
        single_dest = shm_root / 'single'
        result = self.files.download_remote(
            self.space_id, PEER_KEY, 'album', 'a.jpg', dest_override=single_dest,
        )
        self.assertTrue(result['success'], result)
        self.assertEqual((single_dest / 'a.jpg').read_bytes(), b'AAA')

        mirror_dest = shm_root / 'mirror'
        mirrored = self.files.mirror_share(
            self.space_id, PEER_KEY, 'album', str(mirror_dest), path='sub',
        )
        self.assertTrue(mirrored['success'], mirrored)
        self.assertEqual(mirrored['fetched'], 1)
        self.assertEqual((mirror_dest / 'b.jpg').read_bytes(), b'BBBB')

    def test_mirror_share_selected_subfolder_strips_selected_prefix(self) -> None:
        dest_root = self.tmp / 'mirror-sub'
        result = self.files.mirror_share(
            self.space_id, PEER_KEY, 'album', str(dest_root), path='sub',
        )
        self.assertTrue(result['success'], result)
        self.assertEqual(result['path'], 'sub')
        self.assertEqual(result['fetched'], 1)
        self.assertEqual(result['unchanged'], 0)
        self.assertEqual((dest_root / 'b.jpg').read_bytes(), b'BBBB')
        self.assertFalse((dest_root / 'a.jpg').exists())
        self.assertFalse((dest_root / 'sub').exists(), '落地目录对应所选文件夹本身，不重复嵌套')

        again = self.files.mirror_share(
            self.space_id, PEER_KEY, 'album', str(dest_root), path='sub',
        )
        self.assertEqual(again['fetched'], 0, again)
        self.assertEqual(again['unchanged'], 1, again)

    def test_mirror_share_selected_folder_keeps_nested_relative_paths(self) -> None:
        dest_root = self.tmp / 'mirror-album'
        result = self.files.mirror_share(
            self.space_id, PEER_KEY, 'album', str(dest_root), path='',
        )
        self.assertTrue(result['success'], result)
        self.assertEqual(result['fetched'], 3)
        self.assertEqual((dest_root / 'a.jpg').read_bytes(), b'AAA')
        self.assertEqual((dest_root / 'sub' / 'b.jpg').read_bytes(), b'BBBB')
        self.assertEqual((dest_root / 'other' / 'c.jpg').read_bytes(), b'C')

    def test_mirror_share_rejects_traversal_path(self) -> None:
        dest_root = self.tmp / 'mirror-bad'
        with self.assertRaises(MeshError) as ctx:
            self.files.mirror_share(
                self.space_id, PEER_KEY, 'album', str(dest_root), path='../escape',
            )
        self.assertEqual(ctx.exception.code, 'bad_request')
        self.assertFalse(dest_root.exists())


if __name__ == '__main__':
    unittest.main()
