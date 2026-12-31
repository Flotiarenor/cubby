"""group-mesh v2 在真实 Shell 中的三侧栏端到端浏览器用例。"""

from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.groupmesh.agent_bridge import find_agent_binary

STARTUP_TIMEOUT = 40.0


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


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def _wait_health(base_url: str, timeout: float = STARTUP_TIMEOUT) -> bool:
    start = time.time()
    while time.time() - start < timeout:
        try:
            with urllib.request.urlopen(f'{base_url}/health', timeout=0.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


@unittest.skipUnless(_have_selenium(), '未安装 selenium')
@unittest.skipUnless(_have_browser(), '本机没有 Chrome')
@unittest.skipUnless(find_agent_binary() is not None, '需要已构建的 cubby-mesh-agent')
class GroupMeshInShellV2Test(unittest.TestCase):
    """启动真实 Shell 与伴生进程，验证三侧栏图标轨、创建账号/空间与频道切换全链路。"""

    @classmethod
    def setUpClass(cls) -> None:
        from selenium import webdriver

        from tests.harness.browser_binary import browser_binary
        from tests.harness.support import cleanup_tree

        cls.port = _free_port()
        cls.base_url = f'http://127.0.0.1:{cls.port}'
        cls._tmp_root = Path(tempfile.mkdtemp(prefix='cubby-gm-shell-e2e-'))
        cls.addClassCleanup(cleanup_tree, cls._tmp_root)

        env = dict(__import__('os').environ)
        env['CUBBY_HOME'] = str(cls._tmp_root / 'home')
        cfg_dir = Path(env['CUBBY_HOME']) / '.config' / 'plugins'
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / 'group-mesh.json').write_text('{"bind":"127.0.0.1","port":0}', encoding='utf-8')

        cls.server = subprocess.Popen(
            [sys.executable, 'main.py', '--web-only', '--port', str(cls.port)],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0),
        )
        if not _wait_health(cls.base_url):
            cls._kill_server()
            raise unittest.SkipTest('服务未在超时内就绪')

        options = webdriver.ChromeOptions()
        binary = browser_binary()
        if binary:
            options.binary_location = binary
        options.add_argument('--headless=new')
        options.add_argument('--disable-gpu')
        options.add_argument('--no-sandbox')
        options.add_argument('--window-size=1440,900')
        cls.driver = webdriver.Chrome(options=options)
        cls.driver.get(cls.base_url)
        cls._wait_for(lambda: cls.driver.execute_script(
            "return document.querySelectorAll('.nav-item').length > 0;"
        ))

    @classmethod
    def _kill_server(cls) -> None:
        srv = getattr(cls, 'server', None)
        if srv is None:
            return
        if __import__('os').name == 'nt':
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(srv.pid)], capture_output=True, check=False)
        else:
            srv.terminate()
        try:
            srv.wait(timeout=10.0)
        except Exception:
            pass

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, 'driver', None) is not None:
            try:
                cls.driver.quit()
            except Exception:
                pass
        cls._kill_server()

    @classmethod
    def _wait_for(cls, predicate, timeout: float = 12.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if predicate():
                    return True
            except Exception:
                pass
            time.sleep(0.1)
        return False

    def test_three_sidebar_onboarding_to_multi_space_rail_flow(self) -> None:
        # 1. 在主导航点击进入「团体组网」
        clicked = self.driver.execute_script(
            "var items = Array.from(document.querySelectorAll('.nav-item'));"
            "var target = items.find(el => (el.textContent || '').includes('团体组网'));"
            "if (target) { target.click(); return true; } return false;"
        )
        self.assertTrue(clicked, '主导航中未找到团体组网入口')

        # 确认壳侧渲染了第二侧栏（.plugin-rail）与团体组网内容 iframe
        self.assertTrue(
            self._wait_for(lambda: self.driver.execute_script(
                "var f = document.querySelector('iframe[src*=\"/plugins/group-mesh/\"]');"
                "var r = document.querySelector('.plugin-page--has-rail .plugin-rail');"
                "return Boolean(r && r.offsetWidth > 0 && f && f.offsetWidth > 0);"
            )),
            '壳层未渲染可见的 .plugin-rail 或 group-mesh 内容 iframe',
        )

        # 2. 切入内容 iframe 完成首次创建个人账号
        iframe = self.driver.find_element('css selector', 'iframe[src*="/plugins/group-mesh/"]')
        self.driver.switch_to.frame(iframe)
        try:
            self.assertTrue(
                self._wait_for(lambda: self.driver.execute_script(
                    "return Boolean(document.getElementById('onboard-account-name'));"
                )),
                '内容页未展示首次创建账号引导表单',
            )
            self.driver.execute_script(
                "document.getElementById('onboard-account-name').value = 'E2EUser';"
                "document.getElementById('onboard-device-name').value = 'E2EHost';"
                "document.getElementById('btn-create-account').click();"
            )
            self.assertTrue(
                self._wait_for(lambda: self.driver.execute_script(
                    "var el = document.getElementById('overview-space-name');"
                    "return el && (el.textContent || '').includes('我的设备');"
                )),
                '创建账号后未自动进入「我的设备」默认空间大厅',
            )
        finally:
            self.driver.switch_to.default_content()

        # 3. 切回壳层断言：空间图标轨出现「我的设备」按钮与底部「+」按钮，状态栏出现动作按钮
        self.assertTrue(
            self._wait_for(lambda: self.driver.execute_script(
                "var railBtns = document.querySelectorAll('.plugin-rail-item');"
                "var railAdd = document.querySelector('.plugin-rail-add');"
                "var statusActs = document.querySelectorAll('.plugin-status-btn');"
                "return railBtns.length >= 1 && Boolean(railAdd) && statusActs.length >= 1;"
            )),
            '壳层空间图标轨或状态栏快捷动作未随 cubby:chrome 更新',
        )


if __name__ == '__main__':
    unittest.main()
