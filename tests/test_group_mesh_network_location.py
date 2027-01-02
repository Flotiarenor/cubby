"""「网络位置」后端：把共享项完整取到用户指定目录（而不是留占位）。

镜像目标是一个普通本地文件夹，消费方按本地文件工作、**没有** `ensure_file` 钩子可
依赖，所以这里的每一条（整取、幂等增量、目录边界）都是"网络位置"能不能用的前提。

运行：
    venv/Scripts/python -m unittest tests.test_group_mesh_network_location -v
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.harness.app_instance import MeshCluster, boot_prerequisites
from tests.harness.support import cleanup_tree, write_shared

PAGE_PATH = PROJECT_ROOT / 'plugins' / 'group-mesh' / 'frontend' / 'network-location.html'
DOC_PATH = PROJECT_ROOT / 'plugins' / 'group-mesh' / 'AGENTS.md'


class NetworkLocationPageContractTest(unittest.TestCase):
    """网络位置提供方页面：四步多空间流程、空间作用域契约与转义安全。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.html = PAGE_PATH.read_text(encoding='utf-8')

    def test_four_step_flow_and_space_selector_ids(self) -> None:
        for step in (
            '1. 选择空间',
            '2. 选择设备',
            '3. 选择共享项',
            '4. 选择本地落地目录',
        ):
            self.assertIn(step, self.html)
        for dom_id in (
            'nl-spaces',
            'nl-peers',
            'nl-shares',
            'nl-share-browser',
            'nl-folder-up',
            'nl-folder-path',
            'nl-folders',
            'nl-folder-select',
            'nl-folder-back',
            'nl-share-selected',
            'nl-dest-input',
            'nl-dest',
            'nl-pick',
            'nl-run',
            'nl-cancel',
            'nl-note',
        ):
            self.assertIn(f'id="{dom_id}"', self.html, f'缺少 DOM 容器 #{dom_id}')

    def test_all_remote_file_apis_are_space_scoped(self) -> None:
        self.assertIn("call('list_spaces')", self.html)
        peers_call = re.search(
            r"call\('list_peers',\s*\{\s*space_id:\s*\w+,\s*refresh:\s*true\s*\}\)",
            self.html,
        )
        self.assertIsNotNone(peers_call, 'list_peers 必须传 space_id 与 refresh: true')
        remote_call = re.search(
            r"call\('list_remote',\s*\{\s*space_id:\s*\w+,\s*device_id:\s*\w+\s*\}\)",
            self.html,
        )
        self.assertIsNotNone(remote_call, 'list_remote 必须传 space_id 与 device_id')
        mirror_call = re.search(
            r"call\('mirror_share',\s*\{[^}]*space_id:\s*(?:state|snapshot)\.spaceId[^}]*"
            r"device_id:\s*(?:state|snapshot)\.deviceId[^}]*"
            r"share_id:\s*(?:state|snapshot)\.shareId[^}]*"
            r"destination:\s*(?:state|snapshot)\.destination",
            self.html,
            re.DOTALL,
        )
        self.assertIsNotNone(mirror_call, 'mirror_share 必须传 space_id 与完整目标参数')
        self.assertRegex(
            self.html,
            r"call\('mirror_share',\s*\{[^}]*path:\s*snapshot\.remotePath[^}]*\}",
            'mirror_share 必须把所选共享项内文件夹传给后端',
        )
        self.assertIn('list_spaces', self.html)
        # 浏览目录由宿主文档代开，提供方 iframe 不再自己弹会被 420px 视口裁掉的目录选择器
        self.assertIn('pickDestinationLocally', self.html)
        self.assertRegex(
            self.html,
            r"window\.parent\.postMessage\(\{\s*type:\s*MESSAGE_TYPE,\s*action:\s*'browse'",
            '提供方必须向宿主请求打开目录选择器',
        )
        self.assertIn("data.action !== 'browsed'", self.html)
        self.assertIn('normalizeDestination', self.html)
        # 保留驱动器相对路径校验（Windows 盘符后缺分隔符）
        self.assertIn(r'/^[A-Za-z]:[^\\/]/', self.html)

    def test_template_icon_bug_is_fixed_and_no_v1_peer_copy(self) -> None:
        self.assertNotIn('" + nlIcon(', self.html)
        self.assertNotIn('" + nlIcon("', self.html)
        self.assertIn("${nlIcon('monitor')}", self.html)
        self.assertIn("${nlIcon('folder')}", self.html)
        self.assertNotIn('对端', self.html)

    def test_every_template_interpolation_is_escaped_or_a_literal_icon(self) -> None:
        expressions = re.findall(r'\$\{([^{}]*)\}', self.html)
        self.assertTrue(expressions, '页面应通过模板渲染列表条目')
        for expr in expressions:
            normalized = expr.strip()
            self.assertTrue(
                normalized.startswith('esc(')
                or re.fullmatch(r"nlIcon\('[a-z0-9-]+'\)", normalized),
                f'未转义的模板插值：${{{normalized}}}',
            )

    def test_agents_doc_lists_the_space_selector_dom_ids(self) -> None:
        doc = DOC_PATH.read_text(encoding='utf-8')
        self.assertIn('`#nl-spaces`', doc)
        self.assertIn('network-location.html', doc)


_BOOT_OK, _BOOT_REASON = boot_prerequisites()
@unittest.skipUnless(_BOOT_OK, f'本机无法启动应用实例（{_BOOT_REASON}）')
class NetworkLocationTest(unittest.TestCase):
    """「网络位置」后端：把共享项**完整取到用户指定目录**，而不是留占位。

    这条区别是"网络位置"能不能用的关键：镜像目标是一个普通本地文件夹，消费方
    （image-viewer 等）按本地文件工作、**没有** `ensure_file` 钩子可依赖 ——
    留 0 字节占位就是宽高 0×0 与整片 404 缩略图。
    """

    SHARE_ID = 'mirror'
    MTIME_NS = 1_577_836_800_000_000_000          # 2020-01-01T00:00:00Z

    @classmethod
    def setUpClass(cls):
        cls._root = Path(tempfile.mkdtemp(prefix='cubby-mirror-'))
        cls.addClassCleanup(cleanup_tree, cls._root)
        cls.shared = cls._root / 'shared'
        cls.files = {
            '相册/宽幅.jpg': bytes(range(256)) * 4,
            '相册/竖幅.jpg': bytes(reversed(range(256))) * 8,
            '说明.txt': b'mirror me\n',
        }
        write_shared(cls.shared, cls.files)
        for name in cls.files:
            os.utime(cls.shared / name, ns=(cls.MTIME_NS, cls.MTIME_NS))

        cls.cluster = MeshCluster(cls._root / 'instances', names=('owner', 'member'))
        cls.addClassCleanup(cls.cluster.stop)
        cls.cluster.start()
        cls.cluster.form_group()
        cls.cluster.call(cls.cluster.owner, 'add_share',
                         {'space_id': cls.cluster.space_id,
                          'share_id': cls.SHARE_ID, 'path': str(cls.shared), 'read': 'group'})
        cls.cluster.link(cls.cluster.members[0], cls.cluster.start_nodes()[0], name='owner')
        # 目标目录由"用户"提供：这里就是测试进程自己的临时目录，与实例数据根无关
        cls.destination = cls._root / 'mirror-target'
        cls.destination.mkdir()

    @property
    def consumer(self):
        return self.cluster.members[0]

    def _mirror(self, destination=None, **extra):
        return self.cluster.call(self.consumer, 'mirror_share',
                                 {'space_id': self.cluster.space_id,
                                  'device_id': '', 'share_id': self.SHARE_ID,
                                  'destination': str(destination or self.destination), **extra})

    def test_shell_offers_the_provider_to_the_folder_picker(self):
        """壳按 placement 就能发现提供方，且提供方页面拿到壳的引导脚本。

        这是「网络位置」这条路唯一的装配契约：共享目录组件用
        `system_get_plugin_extensions(null, 'network-location')` 发现提供方，再按
        `embedUrl` 嵌 iframe。两处任一断掉，用户看到的都是"点了没反应 / 弹出一个白屏"，
        而单元测试各自都能过 —— 所以这里把「发现 → 取页面 → 页面里有 Bridge」串起来验。
        """
        found = self.consumer.system('system_get_plugin_extensions', None, 'network-location')
        provider = next((ext for ext in (found or []) if ext.get('id') == 'group-mesh'), None)
        self.assertIsNotNone(provider, f'壳没有把 group-mesh 列为网络位置提供方: {found}')

        status, body, _headers = self.consumer.get(str(provider['embedUrl']))
        self.assertEqual(status, 200, '提供方页面必须能取到')
        html = body.decode('utf-8')
        self.assertIn("Bridge.setPrefix('group-mesh')", html,
                      '子页面缺少壳注入的 Bridge —— 点开只会是白屏')
        self.assertIn('/shell/folder-picker.js', html, '提供方复用壳的目录选择器')

    def test_mirror_is_a_plain_local_folder_matching_the_peer(self):
        result = self._mirror()
        self.assertTrue(result['success'], result)
        self.assertEqual(result['error_count'], 0, result)
        for rel in self.files:
            target = self.destination / rel
            # 与**对端当前内容**比（而不是与写死的初始内容比），这样与用例执行顺序无关
            self.assertEqual(target.read_bytes(), (self.shared / rel).read_bytes(), rel)
            self.assertLess(abs(target.stat().st_mtime_ns - self.MTIME_NS), 2_000_000_000,
                            f'{rel} 的 mtime 应当写成对端的值（消费方缓存失效靠它）')

    def test_second_run_only_fetches_what_changed(self):
        self._mirror()
        settled = self._mirror()
        self.assertEqual(settled['fetched'], 0, f'内容没变就不该重传: {settled}')
        self.assertEqual(settled['unchanged'], len(self.files))

        # 对端换掉一个文件（等长内容 + 明显不同的 mtime）
        changed = self.shared / '相册/宽幅.jpg'
        replacement = bytes(reversed(range(256))) * 4
        changed.write_bytes(replacement)
        new_mtime = self.MTIME_NS + 86_400_000_000_000
        os.utime(changed, ns=(new_mtime, new_mtime))

        again = self._mirror()
        self.assertEqual(again['fetched'], 1, f'应当只重取那一个文件: {again}')
        self.assertEqual(again['unchanged'], len(self.files) - 1)
        self.assertEqual((self.destination / '相册/宽幅.jpg').read_bytes(), replacement)

    def test_mirror_can_select_a_subfolder_inside_the_share(self):
        sub_dest = self._root / 'mirror-subfolder'
        result = self._mirror(destination=sub_dest, path='相册')
        self.assertTrue(result['success'], result)
        self.assertEqual(result['path'], '相册')
        self.assertEqual(result['fetched'], 2, result)
        self.assertEqual(result['unchanged'], 0, result)
        for rel in ('宽幅.jpg', '竖幅.jpg'):
            self.assertEqual(
                (sub_dest / rel).read_bytes(), (self.shared / '相册' / rel).read_bytes(), rel,
            )
        self.assertFalse((sub_dest / '说明.txt').exists(), '不应取到所选文件夹之外的文件')
        self.assertFalse((sub_dest / '相册').exists(), '落地目录对应所选文件夹本身，不重复嵌套')

        again = self._mirror(destination=sub_dest, path='相册')
        self.assertEqual(again['fetched'], 0, again)
        self.assertEqual(again['unchanged'], 2, again)

    def test_creates_the_leaf_directory_but_not_a_missing_parent(self):
        """目标目录不存在时的两条边界：补建最后一级，但绝不在缺失的上级下乱造。"""
        def raw(destination):
            return self.consumer.call('group-mesh', 'mirror_share',
                                      {'space_id': self.cluster.space_id,
                                       'device_id': '', 'share_id': self.SHARE_ID,
                                       'destination': str(destination)})

        # 上级存在、叶子不存在 → 建出来并取回（用户"放到图库下这个新文件夹"是常见意图）
        leaf = self._root / 'parent-exists' / '新相册'
        leaf.parent.mkdir()
        result = raw(leaf)
        self.assertTrue(result['success'], result)
        self.assertTrue(leaf.is_dir(), '最后一级目录应当被创建')
        self.assertEqual((leaf / '说明.txt').read_bytes(), self.files['说明.txt'])

        # 上级也不存在 → 拒绝，并指出缺的是哪一级（挡住"粘贴丢了分隔符"这类路径）
        orphan = self._root / 'no-such-parent' / 'x' / 'y'
        result = raw(orphan)
        self.assertFalse(result['success'])
        self.assertIn('上级目录', result['error'])
        self.assertFalse(orphan.exists())

        # 驱动器相对路径（`C:Users...`）不是绝对路径：必须在 resolve 之前就拒掉。
        # 【已实测】分隔符被吃光的路径就是这样进来的，resolve 之后会落在盘符根上。
        if os.name == 'nt':
            result = raw(r'C:UsersADMINI~1AppDataLocalTempnot-a-real-dir')
            self.assertFalse(result['success'])
            self.assertIn('绝对路径', result['error'])

        # 程序数据与身份目录重叠（含子目录与祖先目录）一律拒绝（与 add_share 同一套边界）
        result = raw(Path(self.consumer.data_root) / 'group-mesh' / 'x')
        self.assertFalse(result['success'])
        self.assertIn('不得与程序受保护数据目录重叠', result['error'])



if __name__ == '__main__':
    unittest.main()
