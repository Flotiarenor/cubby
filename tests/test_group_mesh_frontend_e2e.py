"""group-mesh v2 内容页真实无头浏览器用例（桩 Bridge 验证引导态、三频道、常驻横幅与弹窗显隐）。"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

PLUGIN_DIR = PROJECT_ROOT / 'plugins' / 'group-mesh' / 'frontend'
SHELL_PUBLIC = PROJECT_ROOT / 'shell' / 'frontend' / 'public' / 'shell'


def _have_selenium() -> bool:
    try:
        import selenium  # noqa: F401
        from selenium import webdriver  # noqa: F401
        return True
    except Exception:
        return False


def _have_browser() -> bool:
    from tests.harness.browser_binary import browser_binary

    return browser_binary() is not None


def wait_until(predicate, timeout: float = 4.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def text_for(driver, element_id: str) -> str:
    return driver.execute_script(
        'var n = document.getElementById(arguments[0]);'
        'return n ? (n.innerText || n.textContent || "").trim() : "";',
        element_id,
    )


def shell_injection() -> str:
    parts = []
    for name in ('variables.css', 'shared.css', 'base.css', 'effects.css'):
        path = SHELL_PUBLIC / name
        if path.is_file():
            parts.append(f'<style>\n{path.read_text(encoding="utf-8")}\n</style>')
    for js_name in ('toast.js', 'chrome-client.js'):
        path = SHELL_PUBLIC / js_name
        if path.is_file():
            parts.append(f'<script>\n{path.read_text(encoding="utf-8")}\n</script>')
    return '\n'.join(parts)


@unittest.skipUnless(_have_selenium(), '未安装 selenium')
@unittest.skipUnless(_have_browser(), '本机没有可用 Chrome')
class GroupMeshV2FrontendE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from selenium import webdriver

        from tests.harness.browser_binary import browser_binary

        options = webdriver.ChromeOptions()
        binary = browser_binary()
        if binary:
            options.binary_location = binary
        options.add_argument('--headless=new')
        options.add_argument('--disable-gpu')
        options.add_argument('--no-sandbox')
        options.add_argument('--window-size=1360,860')
        cls.driver = webdriver.Chrome(options=options)

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, 'driver', None) is not None:
            cls.driver.quit()

    def _open_with_stub(self, status_payload: dict) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix='cubby-gm-fe-'))
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        (tmp / 'js').mkdir()
        (tmp / 'group-mesh.css').write_text(
            (PLUGIN_DIR / 'group-mesh.css').read_text(encoding='utf-8'),
            encoding='utf-8',
        )
        for source in sorted((PLUGIN_DIR / 'js').glob('*.js')):
            if source.name == 'lan.js' or source.name.startswith('chat'):
                continue
            (tmp / 'js' / source.name).write_text(
                source.read_text(encoding='utf-8'),
                encoding='utf-8',
            )
        stub_script = (
            '<script>\n'
            f'window.__STUB_STATUS = {json.dumps(status_payload, ensure_ascii=False)};\n'
            'window.__CALLS = [];\n'
            'window.__ROLE_ASSIGNMENTS = {};\n'
            'window.Bridge = {\n'
            '  call: function(method, args) {\n'
            '    window.__CALLS.push({method: method, args: args});\n'
            '    if (method === "get_status") return Promise.resolve(window.__STUB_STATUS);\n'
            '    if (method === "list_peers") return Promise.resolve({success:true, peers:[]});\n'
            '    if (method === "remote_cache") return Promise.resolve({success:true, items:[], total_bytes:0});\n'
            '    if (method === "get_space_history") return Promise.resolve({success:true, history:[{roster_id:"abcdef1234567890", version:1, subnet:"100.88.14.0/24", policy_version:1, created_at:1700000000, is_head:true}]});\n'
            '    if (method === "get_invite") return Promise.resolve({success:true, invite:"cubby:stub_invite_code"});\n'
            '    if (method === "get_self_activity") return Promise.resolve({success:true, supported:true, activity:{kind:"game", source:"steam", app_id:"steam:730", exe:"D:/SteamLibrary/steamapps/common/Counter-Strike 2/cs2.exe", name:"Counter-Strike 2", started_at:1700000000, elapsed_seconds:3725, icon:null}});\n'
            '    if (method === "list_space_roles") return Promise.resolve({success:true, roles:(window.__STUB_STATUS.roles||[]), member_roles:window.__ROLE_ASSIGNMENTS, head_id:"h_0"});\n'
            '    if (method === "add_member_role") { var ids=(window.__ROLE_ASSIGNMENTS[args.account_pub]||[]).slice(); if(ids.indexOf(args.role_id)<0) ids.push(args.role_id); window.__ROLE_ASSIGNMENTS[args.account_pub]=ids; return Promise.resolve({success:true, account_pub:args.account_pub, role_ids:ids, member_roles:window.__ROLE_ASSIGNMENTS, roster_id:"h_add"}); }\n'
            '    if (method === "set_member_roles") { if(args.role_ids.length) window.__ROLE_ASSIGNMENTS[args.account_pub]=args.role_ids.slice(); else delete window.__ROLE_ASSIGNMENTS[args.account_pub]; return Promise.resolve({success:true, account_pub:args.account_pub, role_ids:(window.__ROLE_ASSIGNMENTS[args.account_pub]||[]), member_roles:window.__ROLE_ASSIGNMENTS, roster_id:"h_set"}); }\n'
            '    if (method === "wait_changed") return new Promise(function(){});\n'
            '    return Promise.resolve({success:true});\n'
            '  }\n'
            '};\n'
            '</script>'
        )
        raw_html = (PLUGIN_DIR / 'index.html').read_text(encoding='utf-8')
        injected = raw_html.replace('</head>', f'{shell_injection()}\n{stub_script}\n</head>', 1)
        page = tmp / 'index.html'
        page.write_text(injected, encoding='utf-8')
        self.driver.get(page.as_uri())
        return tmp

    def test_uninitialized_onboarding_hides_all_modals_and_shows_legacy_notice(self) -> None:
        self._open_with_stub({
            'success': True,
            'revision': 1,
            'epoch': 'e1',
            'account': {'initialized': False, 'primary': False},
            'spaces': [],
            'space': None,
            'pending_requests': [],
            'pair_requests': [],
            'services': [],
            'local_shares': [],
            'capabilities': {},
            'tun': {'daemon': {}, 'service': {}, 'local': {}},
            'node': {},
            'legacy_unused': True,
        })
        self.assertTrue(wait_until(lambda: '创建新个人账号' in text_for(self.driver, 'onboarding-body')))
        self.assertIn('identity/', text_for(self.driver, 'legacy-banner'))

        visible_modals = self.driver.execute_script(
            'return Array.from(document.querySelectorAll(".modal"))'
            '.filter(m => m.offsetWidth > 0 || m.offsetHeight > 0).map(m => m.id);'
        )
        self.assertEqual(visible_modals, [], f'首屏不应有任何自动弹出的模态框: {visible_modals}')

    def test_active_space_channels_conflict_banner_and_member_drawer(self) -> None:
        sid = 'c' * 32
        self._open_with_stub({
            'success': True,
            'revision': 3,
            'epoch': 'e2',
            'account': {
                'initialized': True,
                'account_pub': 'acct_owner',
                'name': '阿泽',
                'primary': True,
                'role': 'primary',
                'device_id': 'dev_owner123',
                'device_key': 'dkey_owner',
                'device_name': '书房主机',
                'protector': {'tier': 'dpapi'},
            },
            'spaces': [{
                'id': sid, 'name': '联机小队', 'icon': '', 'subnet': '100.88.14.0/24',
                'subnet_epoch': 0, 'role': 'owner', 'policy_version': 1, 'disbanded': False,
                'heads': ['h_a', 'h_b'], 'version': 2, 'conflicted': True,
                'owner_account': 'acct_owner', 'member_count': 2, 'device_count': 3,
                'pending_count': 1, 'tun_desired': True, 'tun_effective': True,
                'announcement': '今晚八点联机测试',
            }],
            'space': {
                'id': sid, 'name': '联机小队', 'icon': '', 'subnet': '100.88.14.0/24',
                'subnet_epoch': 0, 'role': 'owner', 'policy_version': 1, 'disbanded': False,
                'heads': ['h_a', 'h_b'], 'version': 2, 'conflicted': True,
                'owner_account': 'acct_owner', 'member_count': 2, 'device_count': 3,
                'pending_count': 1, 'tun_desired': True, 'tun_effective': True,
                'announcement': '今晚八点联机测试',
            },
            'roster': {
                'space_id': sid,
                'subnet': '100.88.14.0/24',
                'members': [
                    {
                        'account_pub': 'acct_owner', 'name': '阿泽',
                        'devices': [
                            {'device_key': 'dkey_owner', 'device_name': '书房主机', 'vip': '100.88.14.1'},
                            {'device_key': 'dkey_owner_lap', 'device_name': '随身本', 'vip': '100.88.14.2'},
                        ],
                    },
                    {
                        'account_pub': 'acct_bob', 'name': '老白',
                        'devices': [{'device_key': 'dkey_bob', 'device_name': '老白PC', 'vip': '100.88.14.3'}],
                    },
                ],
            },
            'policy': {'space_id': sid, 'version': 1, 'owner_account': 'acct_owner', 'disbanded': False, 'roles': []},
            'roles': [{
                'role_id': 'role_aaaaaaaa', 'name': '夜猫子', 'kind': 'display', 'permissions': [],
                'color': '#22d3ee', 'icon': '🌙', 'position': 30, 'member_accounts': [],
            }],
            'role_assignments': {},
            'role_head_id': 'h_0',
            'pending_requests': [{
                'device_id': 'dev_new', 'device_key': 'dkey_new', 'account_pub': 'acct_new',
                'name': '小林', 'device_name': '小林台式机', 'wg_public': 'wg', 'endpoints': [],
            }],
            'pair_requests': [{
                'offer_id': 'pair_01', 'device_name': '阿泽平板',
                'device_key_fp': '1' * 64, 'tls_fp': '2' * 64, 'wg_fp': '3' * 64, 'state': 'pending',
            }],
            'services': [{
                'id': 'svc_mc', 'name': 'Minecraft 服', 'port': 25565, 'kind': 'game',
                'space_id': sid, 'device_key': 'dkey_owner', 'device_name': '书房主机',
                'host': '100.88.14.1', 'vip': '100.88.14.1', 'published': True,
            }],
            'local_shares': [{'share_id': 'mods', 'path': 'D:/Mods', 'acl': {'read': 'group', 'write': 'owner'}, 'available': True}],
            'conflicts': {
                'space_id': sid, 'base_roster_id': 'h_0', 'lca_member_count': 2, 'subnet_diverged': False,
                'heads': [
                    {'roster_id': 'h_aaaaaaaaaa', 'version': 3, 'writer_name': '阿泽', 'added_members': ['小周'], 'removed_members': [], 'announcement_changed': False},
                    {'roster_id': 'h_bbbbbbbbbb', 'version': 3, 'writer_name': '老白', 'added_members': [], 'removed_members': [], 'announcement_changed': True},
                ],
            },
            'capabilities': {
                'can_write_roster': False, 'can_approve': True, 'can_reject': True,
                'can_edit_announcement': True, 'can_remove_member': True, 'can_issue_auto': True,
                'can_manage_roles': True, 'can_resolve_conflict': True, 'can_rotate_subnet': True,
                'can_publish_service': True, 'can_toggle_tun': True, 'can_pair_devices': True,
            },
            'tun': {
                'daemon': {'available': True, 'running': True, 'data_plane_pq': True, 'interface_name': 'cubby0'},
                'service': {'supported': True, 'installed': True, 'running': True, 'status_text': '服务运行中'},
                'local': {'tun_role': 'dynamic', 'active_spaces': 1},
            },
            'node': {'running': True, 'listening': '[::]:19443'},
            'legacy_unused': False,
        })

        self.assertTrue(wait_until(lambda: '今晚八点联机测试' in text_for(self.driver, 'overview-announcement')))
        self.assertIn('Minecraft 服', text_for(self.driver, 'services-body'))
        self.assertIn('阿泽平板', text_for(self.driver, 'pair-requests-banner'))
        self.assertIn('并发分叉', text_for(self.driver, 'conflict-banner'))
        self.assertIn('小林', text_for(self.driver, 'pending-join-banner'))
        # 活动不占空间大厅卡片：只在成员列表外侧覆盖简介，并在个人资料浮卡中展示。
        self.assertEqual(
            self.driver.execute_script("return document.getElementById('activity-self-card') ? 1 : 0;"),
            0,
        )

        # 切换到 diagnostics 频道并展开右侧按人聚合成员侧栏
        self.driver.execute_script(
            "window.dispatchEvent(new MessageEvent('message', {"
            "  data: {type: 'cubby:view', view: 'diagnostics'},"
            "  origin: location.origin, source: window}));"
            "window.dispatchEvent(new MessageEvent('message', {"
            "  data: {type: 'cubby:action', action: 'members'},"
            "  origin: location.origin, source: window}));"
        )
        self.assertTrue(wait_until(lambda: '端到端加密' in text_for(self.driver, 'account-diag-body')))
        self.assertTrue(wait_until(lambda: '正在玩 Counter-Strike 2' in text_for(self.driver, 'member-drawer-body')))
        self.assertNotIn('已持续', text_for(self.driver, 'member-drawer-body'))
        self.driver.execute_script(
            "document.querySelector('#member-drawer-body .gm-member-row[data-open-profile=\"acct_owner\"]').click();"
        )
        self.assertTrue(wait_until(lambda: '正在玩 Counter-Strike 2' in text_for(self.driver, 'profile-popover')))
        self.assertIn('已持续 1 小时 2 分', text_for(self.driver, 'profile-popover'))
        self.assertIn('随身本', text_for(self.driver, 'profile-popover'))

        # 已删除旧的管理大弹窗与诊断页治理卡片
        for removed_id in ('btn-open-roles-modal', 'roles-modal', 'member-roles-modal', 'announcement-modal', 'governance-card'):
            self.assertEqual(self.driver.execute_script(
                'return document.getElementById(arguments[0]) ? 1 : 0;',
                removed_id,
            ), 0, f'旧节点 #{removed_id} 应已移除')
        self.assertIn('联机小队', text_for(self.driver, 'space-conn-summary-body'))

        # 点击 + 打开内联勾选下拉，不触发外点关闭；可直接勾选添加与点击 × 撤回
        self.driver.execute_script(
            "document.getElementById('btn-toggle-profile-tags').click();"
        )
        self.assertTrue(wait_until(lambda: '夜猫子' in text_for(self.driver, 'profile-popover')))
        self.assertFalse(self.driver.execute_script(
            "return document.getElementById('profile-popover').hidden;"
        ))
        self.driver.execute_script(
            "document.querySelector('#profile-popover [data-member-role-check][data-role-id=\"role_aaaaaaaa\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return window.__CALLS.some(c => c.method === 'set_member_roles'"
            " && c.args.account_pub === 'acct_owner' && c.args.role_ids.indexOf('role_aaaaaaaa') >= 0);"
        )))
        self.assertTrue(wait_until(lambda: bool(self.driver.execute_script(
            "return document.querySelector('#profile-popover [data-remove-member-role=\"role_aaaaaaaa\"]');"
        ))))
        self.driver.execute_script(
            "document.querySelector('#profile-popover [data-remove-member-role=\"role_aaaaaaaa\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return window.__CALLS.some(c => c.method === 'set_member_roles'"
            " && c.args.account_pub === 'acct_owner' && c.args.role_ids.length === 0);"
        )))

        # 底部链接（下拉保持展开状态）关闭浮卡并切换到独立「空间管理」页的「成员管理」且选中该成员
        self.assertTrue(wait_until(lambda: bool(self.driver.execute_script(
            "return document.querySelector('#profile-popover [data-open-gov-member=\"acct_owner\"]');"
        ))))
        self.driver.execute_script(
            "document.querySelector('#profile-popover [data-open-gov-member=\"acct_owner\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return document.getElementById('panel-governance').getAttribute('data-active') === 'true'"
            " && document.getElementById('profile-popover').hidden;"
        )))
        self.assertIn('老白', text_for(self.driver, 'gov-member-list'))
        self.driver.execute_script(
            "var el = document.getElementById('gov-member-search');"
            "el.value = '老白'; el.dispatchEvent(new Event('input', {bubbles: true}));"
        )
        self.assertTrue(wait_until(
            lambda: '阿泽' not in text_for(self.driver, 'gov-member-list')
        ))
        self.driver.execute_script(
            "document.querySelector('[data-gov-member-select=\"acct_bob\"]').click();"
        )
        self.assertTrue(wait_until(lambda: '展示标签' in text_for(self.driver, 'gov-member-detail')))
        self.driver.execute_script(
            "document.querySelector('#gov-member-detail [data-role-id=\"role_aaaaaaaa\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return window.__CALLS.some(c => c.method === 'set_member_roles'"
            " && c.args.account_pub === 'acct_bob');"
        )))

        # 切换到「身份组与权限」分区：验证系统基线与新建身份组
        self.driver.execute_script(
            "document.querySelector('[data-gov-section=\"roles\"]').click();"
        )
        self.assertTrue(wait_until(lambda: '频道主' in text_for(self.driver, 'gov-pane-roles')))
        self.driver.execute_script(
            "document.getElementById('btn-gov-new-role').click();"
        )
        self.assertTrue(wait_until(lambda: bool(self.driver.execute_script(
            "return document.getElementById('gov-role-name');"
        ))))
        self.driver.execute_script(
            "var n = document.getElementById('gov-role-name'); n.value = '夜猫子二号';"
            "n.dispatchEvent(new Event('input', {bubbles: true}));"
            "document.getElementById('btn-gov-role-save').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return window.__CALLS.some(c => c.method === 'upsert_space_role'"
            " && c.args.name === '夜猫子二号' && c.args.kind === 'display');"
        )))

        # 切换到「空间资料与策略」分区：验证内联公告编辑
        self.driver.execute_script(
            "document.querySelector('[data-gov-section=\"settings\"]').click();"
        )
        self.assertTrue(wait_until(lambda: '今晚八点联机测试' in self.driver.execute_script(
            "return document.getElementById('gov-space-ann-input').value;"
        )))

        # 切换到「高级与变更记录」分区：验证变更历史与危险操作
        self.driver.execute_script(
            "document.querySelector('[data-gov-section=\"advanced\"]').click();"
        )
        self.assertTrue(wait_until(lambda: '解散空间' in text_for(self.driver, 'gov-pane-advanced')))


if __name__ == '__main__':
    unittest.main()
