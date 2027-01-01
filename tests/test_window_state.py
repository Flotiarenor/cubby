"""桌面窗口状态与全屏/最小化事件边界的回归用例。

真实 Win32 调用不在单测里执行；这里锁定可测的状态迁移、坐标计算、能力字段与
事件回调不再绕过原生恢复逻辑的契约。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend import window_state as ws


class _Event:
    def __init__(self) -> None:
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self) -> None:
        for handler in list(self.handlers):
            handler()


class _Window:
    def __init__(self) -> None:
        self.events = SimpleNamespace(
            before_show=_Event(),
            maximized=_Event(),
            restored=_Event(),
            resized=_Event(),
            minimized=_Event(),
        )
        self.run_js = mock.Mock()


class WindowStateTests(unittest.TestCase):
    def tearDown(self) -> None:
        ws._saved_fullscreen_state.clear()
        ws._minimize_restore_state.clear()
        ws._window_event_locks.clear()

    def test_window_state_reports_custom_titlebar_only_on_windows(self) -> None:
        window = object()
        with (
            mock.patch.object(ws, '_first_window', return_value=window),
            mock.patch.object(ws, '_windows_hwnd', return_value=0),
            mock.patch.object(ws.sys, 'platform', 'win32'),
        ):
            state = ws.get_window_state()
        self.assertTrue(state['desktop'])
        self.assertTrue(state['custom_titlebar'])

        with (
            mock.patch.object(ws, '_first_window', return_value=window),
            mock.patch.object(ws, '_windows_hwnd', return_value=0),
            mock.patch.object(ws.sys, 'platform', 'linux'),
        ):
            state = ws.get_window_state()
        self.assertTrue(state['desktop'])
        self.assertFalse(state['custom_titlebar'])

    def test_missing_window_state_is_read_only_and_has_no_custom_titlebar(self) -> None:
        with mock.patch.object(ws, '_first_window', return_value=None):
            state = ws.get_window_state()
        self.assertFalse(state['success'])
        self.assertFalse(state['desktop'])
        self.assertFalse(state['custom_titlebar'])

    def test_minimize_moves_fullscreen_snapshot_to_restore_holder(self) -> None:
        saved = {'style': 123, 'rect': (10, 20, 800, 600)}
        ws._saved_fullscreen_state[55] = saved
        with (
            mock.patch.object(ws.sys, 'platform', 'win32'),
            mock.patch.object(ws, '_invoke_on_ui') as invoke,
        ):
            self.assertTrue(ws._win32_exit_fullscreen_for_minimize(None, 55))
            self.assertNotIn(55, ws._saved_fullscreen_state)
            self.assertIs(ws._minimize_restore_state[55], saved)
            invoke.assert_called_once()
            self.assertFalse(invoke.call_args.kwargs['async_'])

            self.assertTrue(ws._win32_finish_minimize_restore(None, 55))
            self.assertNotIn(55, ws._minimize_restore_state)
            self.assertEqual(invoke.call_count, 2)

    def test_minimized_event_exits_fullscreen_and_restored_event_finishes_restore(self) -> None:
        window = _Window()
        hwnd = 77
        ws._saved_fullscreen_state[hwnd] = {'style': 123, 'rect': (0, 0, 800, 600)}

        def fake_exit(_window, target_hwnd):
            saved = ws._saved_fullscreen_state.pop(target_hwnd, None)
            if saved is None:
                return False
            ws._minimize_restore_state[target_hwnd] = saved
            return True

        def fake_finish(_window, target_hwnd):
            return ws._minimize_restore_state.pop(target_hwnd, None) is not None

        with (
            mock.patch.object(ws, '_windows_hwnd', return_value=hwnd),
            mock.patch.object(ws, '_win32_is_zoomed', return_value=False),
            mock.patch.object(ws, '_win32_is_iconic', return_value=False),
            mock.patch.object(ws, '_win32_exit_fullscreen_for_minimize', side_effect=fake_exit) as exit_fs,
            mock.patch.object(ws, '_win32_finish_minimize_restore', side_effect=fake_finish) as finish_fs,
            mock.patch.object(
                ws,
                '_has_pending_minimize_restore',
                side_effect=lambda target_hwnd: target_hwnd in ws._minimize_restore_state,
            ),
        ):
            ws.bind_windows_state_events(window)
            window.events.minimized.fire()
            exit_fs.assert_called_once_with(window, hwnd)
            self.assertNotIn(hwnd, ws._saved_fullscreen_state)
            self.assertIn(hwnd, ws._minimize_restore_state)
            script = window.run_js.call_args.args[0]
            self.assertIn('fullscreen: false', script)

            window.events.restored.fire()
            finish_fs.assert_called_once_with(window, hwnd)
            self.assertNotIn(hwnd, ws._minimize_restore_state)

    def test_drag_restore_position_preserves_negative_monitor_coordinates(self) -> None:
        self.assertEqual(
            ws._drag_restore_position(100, -400, 1000, 700),
            (-400, -416, 1000, 700),
        )
        self.assertEqual(
            ws._drag_restore_position(20, -10, 800, 500),
            (-460, -26, 960, 620),
        )


if __name__ == '__main__':
    unittest.main()
