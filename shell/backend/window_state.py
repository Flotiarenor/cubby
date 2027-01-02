'''
Copyright 2026 Flotiarenor

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.

桌面窗口的窗口态（目前只有全屏）：两条通道的唯一实现。

为什么单独成模块：`system_toggle_fullscreen` 原先在两条通道上有两份实现 ——
HTTP 侧（`file_server.api_proxy`）是一个恒返回失败的桩，桌面 `js_api` 侧切真窗口。
而壳的 `bridge.ts` 在 pywebview 注入 `window.pywebview` 之前就先装上了 HTTP 替身，
`check()` 随即命中它并把它固化成 `_api`：**桌面窗口里的调用实际走的是 HTTP 那条**，
于是「启动后进入全屏」与「切换窗口全屏」在桌面窗口里都不生效。桥的初始化
顺序已按 `pywebviewready` 修正，但两条通道仍必须给出同一个结果 —— 判定只写一处。

`webview` 在函数内导入：`webview.platforms.edgechromium` 在导入期就摸 CLR/WinForms
类型，非 Windows 平台上导入会直接抛异常（`main.py` 里也有同一处说明）。
'''

import ctypes
import logging
import sys
import threading
from typing import Any, Dict, Tuple

log = logging.getLogger(__name__)

#: 本进程是否真的出现过一个桌面窗口。**不能**用"库里有没有 window 对象"代替：
#: pywebview 建窗口时才把对象放进 `webview.windows`，`--web-only` 下永远是空的，
#: 而那时 HTTP 端点必须给出"浏览器访问模式"这个明确的拒绝理由。
_has_window = threading.Event()
#: 最近一次由本应用设置的全屏态（用户用 F11 自己切换时读到的值可能滞后）。
_last_fullscreen = False
_state_lock = threading.Lock()

NO_WINDOW_ERROR = '当前没有桌面窗口（浏览器访问模式无法切换窗口全屏）'


def register_window() -> None:
    """桌面窗口创建后调用：此后 `system_*_window_fullscreen` 才有意义。"""
    _has_window.set()
    log.info('[WindowState] 桌面窗口已登记，全屏接口可用')


def has_window() -> bool:
    with _state_lock:
        return _has_window.is_set()


def _first_window() -> Any:
    """当前窗口对象；没有窗口（含 `--web-only`）或窗口已关闭时返回 None。"""
    try:
        import webview
    except Exception as e:  # 非 Windows / 未安装 GUI 后端
        log.warning(f'[WindowState] 无法导入 webview，按无桌面窗口处理: {e}')
        return None
    windows = getattr(webview, 'windows', None) or []
    return windows[0] if windows else None


def get_state() -> Dict[str, Any]:
    """当前窗口全屏态。没有桌面窗口时 `success=False` 并给出原因。"""
    global _last_fullscreen

    window = _first_window()
    if window is None:
        return {'success': False, 'error': NO_WINDOW_ERROR, 'desktop': False}
    hwnd = _windows_hwnd(window)
    if hwnd:
        with _state_lock:
            fs = hwnd in _saved_fullscreen_state
            _last_fullscreen = fs
        return {'success': True, 'fullscreen': fs, 'desktop': True}
    value = getattr(window, 'fullscreen', None)
    # 取不到属性（旧版 pywebview / 后端未实现）时退回本应用记录的值：
    # 报告"暂时读不到"比报告一个猜出来的状态更有用。
    if isinstance(value, bool):
        with _state_lock:
            _last_fullscreen = value
        return {'success': True, 'fullscreen': value, 'desktop': True}
    with _state_lock:
        known = _last_fullscreen
    return {'success': True, 'fullscreen': known, 'desktop': True, 'estimated': True}


if sys.platform == 'win32':
    from ctypes import wintypes as _wintypes

    class _WinRect(ctypes.Structure):
        _fields_ = [
            ('left', _wintypes.LONG),
            ('top', _wintypes.LONG),
            ('right', _wintypes.LONG),
            ('bottom', _wintypes.LONG),
        ]

    class _WinPoint(ctypes.Structure):
        _fields_ = [('x', _wintypes.LONG), ('y', _wintypes.LONG)]

    class _WinPlacement(ctypes.Structure):
        _fields_ = [
            ('length', _wintypes.UINT),
            ('flags', _wintypes.UINT),
            ('showCmd', _wintypes.UINT),
            ('ptMinPosition', _WinPoint),
            ('ptMaxPosition', _WinPoint),
            ('rcNormalPosition', _WinRect),
        ]

    class _WinMonitorInfo(ctypes.Structure):
        _fields_ = [
            ('cbSize', _wintypes.DWORD),
            ('rcMonitor', _WinRect),
            ('rcWork', _WinRect),
            ('dwFlags', _wintypes.DWORD),
        ]

    class _WinMargins(ctypes.Structure):
        _fields_ = [
            ('cxLeftWidth', ctypes.c_int),
            ('cxRightWidth', ctypes.c_int),
            ('cyTopHeight', ctypes.c_int),
            ('cyBottomHeight', ctypes.c_int),
        ]


def _win32_set_fullscreen(window: Any, hwnd: int, enabled: bool) -> bool:
    """Windows 原生全屏切换：不破坏无标题栏可缩放样式，退出时精确还原全屏前尺寸与状态。"""
    if sys.platform != 'win32':
        return False
    ok = [False]

    def _apply() -> None:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        is_64 = ctypes.sizeof(ctypes.c_void_p) == 8

        get_wnd_long = user32.GetWindowLongPtrW if is_64 else user32.GetWindowLongW
        get_wnd_long.argtypes = [wintypes.HWND, ctypes.c_int]
        get_wnd_long.restype = ctypes.c_ssize_t

        # 统一使用 c_void_p，避免与 install_windows_frameless_chrome 的 GWLP_WNDPROC argtypes 互相覆盖
        set_wnd_long = user32.SetWindowLongPtrW if is_64 else user32.SetWindowLongW
        set_wnd_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        set_wnd_long.restype = ctypes.c_void_p

        get_placement = user32.GetWindowPlacement
        get_placement.argtypes = [wintypes.HWND, ctypes.POINTER(_WinPlacement)]
        get_placement.restype = wintypes.BOOL

        set_placement = user32.SetWindowPlacement
        set_placement.argtypes = [wintypes.HWND, ctypes.POINTER(_WinPlacement)]
        set_placement.restype = wintypes.BOOL

        monitor_from_window = user32.MonitorFromWindow
        monitor_from_window.argtypes = [wintypes.HWND, wintypes.DWORD]
        monitor_from_window.restype = wintypes.HMONITOR

        get_monitor_info = user32.GetMonitorInfoW
        get_monitor_info.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_WinMonitorInfo)]
        get_monitor_info.restype = wintypes.BOOL

        show_window = user32.ShowWindow
        show_window.argtypes = [wintypes.HWND, ctypes.c_int]
        show_window.restype = wintypes.BOOL

        set_window_pos = user32.SetWindowPos
        set_window_pos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        set_window_pos.restype = wintypes.BOOL

        extend_frame = dwmapi.DwmExtendFrameIntoClientArea
        extend_frame.argtypes = [wintypes.HWND, ctypes.POINTER(_WinMargins)]
        extend_frame.restype = ctypes.c_long

        if enabled:
            with _state_lock:
                _minimize_restore_state.pop(hwnd, None)
                saved = _saved_fullscreen_state.get(hwnd)
            if saved is None:
                was_max = _win32_is_zoomed(hwnd)
                orig_style = int(get_wnd_long(hwnd, _GWL_STYLE))
                wp = _WinPlacement()
                wp.length = ctypes.sizeof(_WinPlacement)
                has_wp = bool(get_placement(hwnd, ctypes.byref(wp)))
                if has_wp:
                    rc = wp.rcNormalPosition
                    normal_rect = (int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top))
                    wp_snapshot = {
                        'flags': int(wp.flags),
                        'show_cmd': int(wp.showCmd),
                        'min_pos': (int(wp.ptMinPosition.x), int(wp.ptMinPosition.y)),
                        'max_pos': (int(wp.ptMaxPosition.x), int(wp.ptMaxPosition.y)),
                        'normal_rect': (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)),
                    }
                else:
                    normal_rect = (100, 100, 1280, 800)
                    wp_snapshot = None
                with _state_lock:
                    _saved_fullscreen_state[hwnd] = {
                        'was_maximized': was_max,
                        'rect': normal_rect,
                        'style': orig_style,
                        'wp': wp_snapshot,
                    }
                if was_max:
                    show_window(hwnd, _SW_RESTORE)
                # 必须移除 WS_OVERLAPPEDWINDOW（含 WS_CAPTION / WS_THICKFRAME）：
                # 1) Windows Shell 才会把窗口识别为真全屏并自动将任务栏压在视频下方；
                # 2) 消除右侧/底部的 7-8px 不可见缩放边框缝隙，画面四边严丝合缝贴紧显示器。
                set_wnd_long(hwnd, _GWL_STYLE, ctypes.c_void_p((orig_style & ~_WS_OVERLAPPEDWINDOW) & 0xFFFFFFFF))
            else:
                cur_style = int(get_wnd_long(hwnd, _GWL_STYLE))
                if cur_style & _WS_OVERLAPPEDWINDOW:
                    set_wnd_long(hwnd, _GWL_STYLE, ctypes.c_void_p((cur_style & ~_WS_OVERLAPPEDWINDOW) & 0xFFFFFFFF))
            zero_margins = _WinMargins(0, 0, 0, 0)
            extend_frame(hwnd, ctypes.byref(zero_margins))
            hmon = monitor_from_window(hwnd, _MONITOR_DEFAULTTONEAREST)
            mi = _WinMonitorInfo()
            mi.cbSize = ctypes.sizeof(_WinMonitorInfo)
            if hmon and get_monitor_info(hmon, ctypes.byref(mi)):
                rm = mi.rcMonitor
                set_window_pos(
                    hwnd,
                    _HWND_TOP,
                    int(rm.left),
                    int(rm.top),
                    int(rm.right - rm.left),
                    int(rm.bottom - rm.top),
                    _SWP_NOOWNERZORDER | _SWP_FRAMECHANGED,
                )
            ok[0] = True
            return

        with _state_lock:
            saved = _saved_fullscreen_state.pop(hwnd, None)
        if saved is not None:
            orig_style = saved.get('style')
            if isinstance(orig_style, int) and orig_style:
                set_wnd_long(hwnd, _GWL_STYLE, ctypes.c_void_p(orig_style & 0xFFFFFFFF))
            wp_data = saved.get('wp')
            if isinstance(wp_data, dict):
                wp = _WinPlacement()
                wp.length = ctypes.sizeof(_WinPlacement)
                wp.flags = int(wp_data['flags'])
                wp.showCmd = int(wp_data['show_cmd'])
                wp.ptMinPosition = _WinPoint(int(wp_data['min_pos'][0]), int(wp_data['min_pos'][1]))
                wp.ptMaxPosition = _WinPoint(int(wp_data['max_pos'][0]), int(wp_data['max_pos'][1]))
                nl, nt, nr, nb = wp_data['normal_rect']
                wp.rcNormalPosition = _WinRect(int(nl), int(nt), int(nr), int(nb))
                set_placement(hwnd, ctypes.byref(wp))
                set_window_pos(
                    hwnd,
                    0,
                    0,
                    0,
                    0,
                    0,
                    _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOOWNERZORDER | _SWP_FRAMECHANGED,
                )
            else:
                left, top, width, height = saved['rect']
                set_window_pos(
                    hwnd,
                    0,
                    left,
                    top,
                    max(320, width),
                    max(240, height),
                    _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
                )
                if saved.get('was_maximized'):
                    show_window(hwnd, _SW_MAXIMIZE)
            margins = _WinMargins(0, 0, 1, 0)
            extend_frame(hwnd, ctypes.byref(margins))
        ok[0] = True

    try:
        _invoke_on_ui(window, _apply, async_=False)
    except Exception as e:
        log.error(f'[WindowState] Windows 原生全屏切换失败: {e}')
        return False
    return ok[0]


def _push_window_state(window: Any, *, maximized: bool, fullscreen: bool) -> None:
    run_js = getattr(window, 'run_js', None)
    if not callable(run_js):
        return
    max_js = 'true' if maximized else 'false'
    fs_js = 'true' if fullscreen else 'false'
    script = (
        "window.dispatchEvent(new CustomEvent('cubby:window-state',"
        f" {{ detail: {{ maximized: {max_js}, fullscreen: {fs_js} }} }}));"
    )
    try:
        run_js(script)
    except Exception:
        pass


def set_fullscreen(enabled) -> Dict[str, Any]:
    """把窗口切到指定全屏态。取值必须是布尔值：非布尔值直接拒绝，不猜测意图。"""
    global _last_fullscreen, _last_maximized

    if not isinstance(enabled, bool):
        return {'success': False, 'error': f'取值必须是布尔值，实际是 {type(enabled).__name__}'}
    window = _first_window()
    if window is None:
        return {'success': False, 'error': NO_WINDOW_ERROR, 'desktop': False}
    hwnd = _windows_hwnd(window)
    if hwnd:
        if not _win32_set_fullscreen(window, hwnd, enabled):
            return {'success': False, 'error': '切换全屏失败'}
        zoomed = _win32_is_zoomed(hwnd)
        with _state_lock:
            _last_fullscreen = enabled
            _last_maximized = zoomed
        _push_window_state(window, maximized=zoomed, fullscreen=enabled)
        log.info(f'[WindowState] 窗口全屏已{"开启" if enabled else "关闭"}')
        return {'success': True, 'fullscreen': enabled, 'desktop': True}
    try:
        if _needs_toggle(window, enabled):
            # pywebview 的 toggle_fullscreen() 是**无条件翻转**：重复调用会把状态
            # 翻回去，所以只在目标态与当前态不一致时调它。
            window.toggle_fullscreen()
    except Exception as e:
        log.error(f'[WindowState] 切换全屏失败: {e}')
        return {'success': False, 'error': f'切换全屏失败: {e}'}
    with _state_lock:
        _last_fullscreen = enabled
    log.info(f'[WindowState] 窗口全屏已{"开启" if enabled else "关闭"}')
    return {'success': True, 'fullscreen': enabled, 'desktop': True}


def toggle_fullscreen() -> Dict[str, Any]:
    """在两种全屏态之间切换（设置页的「切换窗口全屏」）。"""
    current = get_state()
    if not current.get('success'):
        return current
    return set_fullscreen(not current.get('fullscreen', False))


_last_maximized = False
_installed_wndprocs: Dict[int, Tuple[Any, int]] = {}
_saved_fullscreen_state: Dict[int, Dict[str, Any]] = {}
_minimize_restore_state: Dict[int, Dict[str, Any]] = {}
_window_event_locks: Dict[int, threading.RLock] = {}

_GWLP_WNDPROC = -4
_GWL_STYLE = -16
_WS_OVERLAPPEDWINDOW = 0x00CF0000
_WM_NCDESTROY = 0x0082
_WM_NCCALCSIZE = 0x0083
_WM_NCLBUTTONDOWN = 0x00A1
_VK_LBUTTON = 0x01
_HWND_TOP = 0
_MONITOR_DEFAULTTONEAREST = 2
_SW_MAXIMIZE = 3
_SW_SHOWMINIMIZED = 2
_SW_RESTORE = 9
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_NOOWNERZORDER = 0x0200
_SM_CYFRAME = 33
_SM_CXPADDEDBORDER = 92
_ABM_GETSTATE = 0x00000004
_ABM_GETTASKBARPOS = 0x00000005
_ABS_AUTOHIDE = 0x0000001
_ABE_LEFT = 0
_ABE_TOP = 1
_ABE_RIGHT = 2
_ABE_BOTTOM = 3
_HT_MAP: Dict[str, int] = {
    'caption': 2,
    'left': 10,
    'right': 11,
    'top': 12,
    'top-left': 13,
    'top-right': 14,
    'bottom': 15,
    'bottom-left': 16,
    'bottom-right': 17,
}


def _windows_hwnd(window: Any) -> int:
    """从 pywebview WinForms 窗口对象读取原生 Win32 HWND；不可用返回 0。"""
    if sys.platform != 'win32' or window is None:
        return 0
    native = getattr(window, 'native', None)
    handle = getattr(native, 'Handle', None) if native is not None else None
    if handle is None:
        return 0
    try:
        if hasattr(handle, 'ToInt64'):
            return int(handle.ToInt64())
        if hasattr(handle, 'ToInt32'):
            return int(handle.ToInt32())
        return int(handle)
    except Exception:
        return 0


def _invoke_on_ui(window: Any, fn: Any, *, async_: bool = True) -> bool:
    """将回调封送到 WinForms STA UI 线程执行（非 UI 线程调 ReleaseCapture 会静默失效）。"""
    native = getattr(window, 'native', None)
    if native is None:
        fn()
        return True
    try:
        if not getattr(native, 'InvokeRequired', False):
            fn()
            return True
        from System import Action  # type: ignore[import-not-found]
        delegate = Action(fn)
        if async_ and hasattr(native, 'BeginInvoke'):
            native.BeginInvoke(delegate)
        elif hasattr(native, 'Invoke'):
            native.Invoke(delegate)
        else:
            fn()
        return True
    except Exception as e:
        log.debug(f'[WindowState] UI 线程封送回退直接调用: {e}')
        fn()
        return True


def _win32_is_zoomed(hwnd: int) -> bool:
    if sys.platform != 'win32' or not hwnd:
        return False
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    fn = user32.IsZoomed
    fn.argtypes = [wintypes.HWND]
    fn.restype = wintypes.BOOL
    return bool(fn(hwnd))


def _win32_is_iconic(hwnd: int) -> bool:
    """窗口当前是否处于最小化状态（Win32 IsIconic）。"""
    if sys.platform != 'win32' or not hwnd:
        return False
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    fn = user32.IsIconic
    fn.argtypes = [wintypes.HWND]
    fn.restype = wintypes.BOOL
    return bool(fn(hwnd))


def _window_event_lock(hwnd: int) -> threading.RLock:
    with _state_lock:
        lock = _window_event_locks.get(hwnd)
        if lock is None:
            lock = threading.RLock()
            _window_event_locks[hwnd] = lock
        return lock


def _win32_apply_saved_frame(hwnd: int, saved: Dict[str, Any], *, keep_minimized: bool) -> None:
    """把全屏前的样式、位置和 DWM 边框重新应用回窗口。

    `keep_minimized=True` 用于最小化事件：只恢复普通窗口帧与最小化时的普通位置，
    不把窗口从任务栏弹回来；真正的恢复事件到达后再按 `saved['wp']` 恢复原最大化态。
    """
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    is_64 = ctypes.sizeof(ctypes.c_void_p) == 8

    set_wnd_long = user32.SetWindowLongPtrW if is_64 else user32.SetWindowLongW
    set_wnd_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    set_wnd_long.restype = ctypes.c_void_p

    set_placement = user32.SetWindowPlacement
    set_placement.argtypes = [wintypes.HWND, ctypes.POINTER(_WinPlacement)]
    set_placement.restype = wintypes.BOOL

    show_window = user32.ShowWindow
    show_window.argtypes = [wintypes.HWND, ctypes.c_int]
    show_window.restype = wintypes.BOOL

    set_window_pos = user32.SetWindowPos
    set_window_pos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    set_window_pos.restype = wintypes.BOOL

    extend_frame = dwmapi.DwmExtendFrameIntoClientArea
    extend_frame.argtypes = [wintypes.HWND, ctypes.POINTER(_WinMargins)]
    extend_frame.restype = ctypes.c_long

    orig_style = saved.get('style')
    if isinstance(orig_style, int) and orig_style:
        set_wnd_long(hwnd, _GWL_STYLE, ctypes.c_void_p(orig_style & 0xFFFFFFFF))

    wp_data = saved.get('wp')
    if isinstance(wp_data, dict):
        wp = _WinPlacement()
        wp.length = ctypes.sizeof(_WinPlacement)
        wp.flags = int(wp_data['flags'])
        wp.showCmd = _SW_SHOWMINIMIZED if keep_minimized else int(wp_data['show_cmd'])
        wp.ptMinPosition = _WinPoint(int(wp_data['min_pos'][0]), int(wp_data['min_pos'][1]))
        wp.ptMaxPosition = _WinPoint(int(wp_data['max_pos'][0]), int(wp_data['max_pos'][1]))
        nl, nt, nr, nb = wp_data['normal_rect']
        wp.rcNormalPosition = _WinRect(int(nl), int(nt), int(nr), int(nb))
        set_placement(hwnd, ctypes.byref(wp))
        if not keep_minimized:
            set_window_pos(
                hwnd,
                0,
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOOWNERZORDER | _SWP_FRAMECHANGED,
            )
    else:
        left, top, width, height = saved['rect']
        flags = _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED
        set_window_pos(
            hwnd,
            0,
            left,
            top,
            max(320, width),
            max(240, height),
            flags,
        )
        if not keep_minimized and saved.get('was_maximized'):
            show_window(hwnd, _SW_MAXIMIZE)

    margins = _WinMargins(0, 0, 1, 0)
    extend_frame(hwnd, ctypes.byref(margins))


def _win32_exit_fullscreen_for_minimize(window: Any, hwnd: int) -> bool:
    """最小化路径退出 Win32 原生全屏，但把恢复所需快照留到 restored 事件。"""
    if sys.platform != 'win32' or not hwnd:
        return False
    with _state_lock:
        saved = _saved_fullscreen_state.pop(hwnd, None)
        if saved is None:
            return False
        _minimize_restore_state[hwnd] = saved
    try:
        _invoke_on_ui(
            window,
            lambda: _win32_apply_saved_frame(hwnd, saved, keep_minimized=True),
            async_=False,
        )
    except Exception as e:
        log.error(f'[WindowState] 最小化时退出全屏失败: {e}')
    return True


def _has_pending_minimize_restore(hwnd: int) -> bool:
    with _state_lock:
        return hwnd in _minimize_restore_state


def _win32_finish_minimize_restore(window: Any, hwnd: int) -> bool:
    """任务栏恢复后把全屏前保存的普通/最大化位置真正还原。"""
    if sys.platform != 'win32' or not hwnd:
        return False
    with _state_lock:
        saved = _minimize_restore_state.pop(hwnd, None)
    if saved is None:
        return False
    try:
        _invoke_on_ui(
            window,
            lambda: _win32_apply_saved_frame(hwnd, saved, keep_minimized=False),
            async_=False,
        )
    except Exception as e:
        log.error(f'[WindowState] 任务栏恢复窗口失败: {e}')
        return False
    return True


def install_windows_frameless_chrome(window: Any) -> bool:
    """在 Windows 原生可调尺寸窗口上去除系统标题栏，同时保留：

    - 边缘与四角的系统原生缩放手势与鼠标箭头；
    - 最大化严格贴合工作区（rcWork）并兼顾自动隐藏任务栏，绝不遮挡任务栏；
    - Windows 11 原生圆角、阴影与 Aero Snap 贴靠。
    """
    if sys.platform != 'win32':
        return False
    result = [False]

    def _do_install() -> None:
        hwnd = _windows_hwnd(window)
        if not hwnd:
            return
        with _state_lock:
            if hwnd in _installed_wndprocs:
                result[0] = True
                return
        try:
            from ctypes import wintypes

            class _NCCALCSIZE_PARAMS(ctypes.Structure):
                _fields_ = [('rgrc', _WinRect * 3), ('lppos', ctypes.c_void_p)]

            class _APPBARDATA(ctypes.Structure):
                _fields_ = [
                    ('cbSize', wintypes.DWORD),
                    ('hWnd', wintypes.HWND),
                    ('uCallbackMessage', wintypes.UINT),
                    ('uEdge', wintypes.UINT),
                    ('rc', _WinRect),
                    ('lParam', ctypes.c_ssize_t),
                ]

            user32 = ctypes.windll.user32
            dwmapi = ctypes.windll.dwmapi
            shell32 = ctypes.windll.shell32
            is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
            lresult_t = ctypes.c_ssize_t
            wparam_t = ctypes.c_size_t
            lparam_t = ctypes.c_ssize_t
            wndproc_t = ctypes.WINFUNCTYPE(lresult_t, wintypes.HWND, wintypes.UINT, wparam_t, lparam_t)

            set_wnd_long = user32.SetWindowLongPtrW if is_64 else user32.SetWindowLongW
            set_wnd_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
            set_wnd_long.restype = ctypes.c_void_p

            call_wnd_proc = user32.CallWindowProcW
            call_wnd_proc.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wparam_t, lparam_t]
            call_wnd_proc.restype = lresult_t

            is_zoomed = user32.IsZoomed
            is_zoomed.argtypes = [wintypes.HWND]
            is_zoomed.restype = wintypes.BOOL

            set_window_pos = user32.SetWindowPos
            set_window_pos.argtypes = [
                wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]
            set_window_pos.restype = wintypes.BOOL

            extend_frame = dwmapi.DwmExtendFrameIntoClientArea
            extend_frame.argtypes = [wintypes.HWND, ctypes.POINTER(_WinMargins)]
            extend_frame.restype = ctypes.c_long

            sh_appbar = shell32.SHAppBarMessage
            sh_appbar.argtypes = [wintypes.DWORD, ctypes.POINTER(_APPBARDATA)]
            sh_appbar.restype = ctypes.c_size_t

            get_dpi_for_window = getattr(user32, 'GetDpiForWindow', None)
            if get_dpi_for_window is not None:
                get_dpi_for_window.argtypes = [wintypes.HWND]
                get_dpi_for_window.restype = wintypes.UINT
            get_metrics_dpi = getattr(user32, 'GetSystemMetricsForDpi', None)
            if get_metrics_dpi is not None:
                get_metrics_dpi.argtypes = [ctypes.c_int, wintypes.UINT]
                get_metrics_dpi.restype = ctypes.c_int

            def _frame_y(target_hwnd: int) -> int:
                if get_dpi_for_window is not None and get_metrics_dpi is not None:
                    dpi = int(get_dpi_for_window(target_hwnd)) or 96
                    return int(get_metrics_dpi(_SM_CYFRAME, dpi)) + int(get_metrics_dpi(_SM_CXPADDEDBORDER, dpi))
                return int(user32.GetSystemMetrics(_SM_CYFRAME)) + int(user32.GetSystemMetrics(_SM_CXPADDEDBORDER))

            def _inset_for_autohide_taskbar(rect: _WinRect) -> None:
                abd = _APPBARDATA()
                abd.cbSize = ctypes.sizeof(_APPBARDATA)
                state = int(sh_appbar(_ABM_GETSTATE, ctypes.byref(abd)))
                if not (state & _ABS_AUTOHIDE):
                    return
                if not sh_appbar(_ABM_GETTASKBARPOS, ctypes.byref(abd)):
                    return
                edge = int(abd.uEdge)
                if edge == _ABE_BOTTOM:
                    rect.bottom -= 1
                elif edge == _ABE_TOP:
                    rect.top += 1
                elif edge == _ABE_LEFT:
                    rect.left += 1
                elif edge == _ABE_RIGHT:
                    rect.right -= 1

            orig_holder = [0]

            @wndproc_t
            def _wndproc(h: int, msg: int, wp: int, lp: int) -> int:
                orig = orig_holder[0]
                if msg == _WM_NCCALCSIZE and wp != 0 and lp != 0:
                    params = ctypes.cast(lp, ctypes.POINTER(_NCCALCSIZE_PARAMS)).contents
                    orig_top = int(params.rgrc[0].top)
                    call_wnd_proc(orig, h, msg, wp, lp)
                    with _state_lock:
                        in_fs = h in _saved_fullscreen_state
                    if in_fs:
                        params.rgrc[0].top = orig_top
                    elif is_zoomed(h):
                        params.rgrc[0].top = orig_top + _frame_y(h)
                        _inset_for_autohide_taskbar(params.rgrc[0])
                    else:
                        params.rgrc[0].top = orig_top
                    return 0
                if msg == _WM_NCDESTROY:
                    set_wnd_long(h, _GWLP_WNDPROC, orig)
                    with _state_lock:
                        _installed_wndprocs.pop(h, None)
                        _saved_fullscreen_state.pop(h, None)
                        _minimize_restore_state.pop(h, None)
                return int(call_wnd_proc(orig, h, msg, wp, lp))

            cb_ptr = ctypes.cast(_wndproc, ctypes.c_void_p).value
            if not cb_ptr:
                return
            prev = set_wnd_long(hwnd, _GWLP_WNDPROC, cb_ptr)
            if not prev:
                return
            orig_holder[0] = int(prev)
            with _state_lock:
                _installed_wndprocs[hwnd] = (_wndproc, int(prev))

            margins = _WinMargins(0, 0, 1, 0)
            extend_frame(hwnd, ctypes.byref(margins))
            set_window_pos(
                hwnd,
                0,
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
            )
            log.info('[WindowState] 已启用 Windows 无标题栏可缩放原生窗口帧')
            result[0] = True
        except Exception as e:
            log.warning(f'[WindowState] 启用 Windows 原生无标题栏帧失败: {e}')

    _invoke_on_ui(window, _do_install, async_=False)
    return result[0]


def bind_windows_state_events(window: Any) -> None:
    """监听窗口最大化/还原/最小化/缩放事件并推送给前端，确保顶栏图标、缩放热区与全屏态始终同步。"""
    if window is None or not hasattr(window, 'events'):
        return
    last_pushed: list[Tuple[bool, bool] | None] = [None]

    def _sync_to_frontend(*, force_exit_fs: bool = False) -> None:
        global _last_maximized, _last_fullscreen
        hwnd = _windows_hwnd(window)
        if not hwnd:
            return
        # pywebview 的事件回调各自在线程池线程执行；按窗口串行化，避免
        # 最小化/恢复/缩放同时到达时以相反顺序把旧状态推给前端。
        with _window_event_lock(hwnd):
            if force_exit_fs:
                _win32_exit_fullscreen_for_minimize(window, hwnd)
            elif not _win32_is_iconic(hwnd) and _has_pending_minimize_restore(hwnd):
                _win32_finish_minimize_restore(window, hwnd)
            zoomed = _win32_is_zoomed(hwnd)
            with _state_lock:
                fs = hwnd in _saved_fullscreen_state
                _last_maximized = zoomed
                _last_fullscreen = fs
            pair = (zoomed, fs)
            if last_pushed[0] == pair:
                return
            last_pushed[0] = pair
            _push_window_state(window, maximized=zoomed, fullscreen=fs)

    def _on_minimized(*_args: Any, **_kwargs: Any) -> None:
        _sync_to_frontend(force_exit_fs=True)

    for ev_name in ('maximized', 'restored', 'resized'):
        ev = getattr(window.events, ev_name, None)
        if ev is not None:
            try:
                ev += lambda *_a, **_k: _sync_to_frontend()
            except Exception:
                pass
    min_ev = getattr(window.events, 'minimized', None)
    if min_ev is not None:
        try:
            min_ev += _on_minimized
        except Exception:
            pass


def get_window_state() -> Dict[str, Any]:
    """返回桌面窗口当前最大化与全屏态（前端初始化同步用）。"""
    global _last_maximized
    window = _first_window()
    if window is None:
        return {
            'success': False,
            'error': NO_WINDOW_ERROR,
            'desktop': False,
            'maximized': False,
            'custom_titlebar': False,
        }
    hwnd = _windows_hwnd(window)
    if hwnd:
        zoomed = _win32_is_zoomed(hwnd)
        with _state_lock:
            _last_maximized = zoomed
    else:
        with _state_lock:
            zoomed = _last_maximized
    return {
        'success': True,
        'desktop': True,
        'maximized': zoomed,
        # 只有 Win32 走自绘无标题栏；Linux/macOS 保留原生标题栏，前端据此不渲染
        # 自定义标题栏。这里是宿主能力，真实桌面窗口身份由主窗口 URL 标记确定。
        'custom_titlebar': sys.platform == 'win32',
    }


def _post_nc_lbuttondown(hit_test: int) -> Dict[str, Any]:
    window = _first_window()
    if window is None:
        return {'success': False, 'error': NO_WINDOW_ERROR, 'desktop': False}
    hwnd = _windows_hwnd(window)
    if not hwnd:
        return {'success': False, 'error': '当前平台不支持原生拖动/缩放', 'desktop': True}

    def _run_on_ui() -> None:
        try:
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            get_key = user32.GetAsyncKeyState
            get_key.argtypes = [ctypes.c_int]
            get_key.restype = ctypes.c_short
            if not (int(get_key(_VK_LBUTTON)) & 0x8000):
                return

            get_cursor = user32.GetCursorPos
            get_cursor.argtypes = [ctypes.POINTER(wintypes.POINT)]
            get_cursor.restype = wintypes.BOOL
            pt = wintypes.POINT()
            if not get_cursor(ctypes.byref(pt)):
                return

            release_capture = user32.ReleaseCapture
            release_capture.argtypes = []
            release_capture.restype = wintypes.BOOL

            post_msg = user32.PostMessageW
            post_msg.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
            post_msg.restype = wintypes.BOOL

            lparam = ctypes.c_ssize_t(((int(pt.y) & 0xFFFF) << 16) | (int(pt.x) & 0xFFFF)).value
            release_capture()
            post_msg(hwnd, _WM_NCLBUTTONDOWN, hit_test, lparam)
        except Exception as e:
            log.error(f'[WindowState] UI 线程触发原生窗口手势失败: {e}')

    _invoke_on_ui(window, _run_on_ui, async_=True)
    return {'success': True, 'desktop': True}


def _drag_restore_position(
    cursor_x: int,
    cursor_y: int,
    width: int,
    height: int,
) -> Tuple[int, int, int, int]:
    """全屏拖出时按全局屏幕坐标定位窗口，保留位于主屏上方显示器的负 Y。"""
    w = max(960, int(width))
    h = max(620, int(height))
    return int(cursor_x) - w // 2, int(cursor_y) - 16, w, h


def start_window_drag() -> Dict[str, Any]:
    """触发 Windows 原生标题栏拖动（支持 Aero Snap、全屏拖出还原与拖动取消最大化）。"""
    global _last_fullscreen, _last_maximized
    window = _first_window()
    if window is None:
        return {'success': False, 'error': NO_WINDOW_ERROR, 'desktop': False}
    hwnd = _windows_hwnd(window)
    if hwnd:
        with _state_lock:
            saved = _saved_fullscreen_state.pop(hwnd, None)
        if saved is not None:
            # 从 OS 全屏拖动顶栏时：先恢复窗口样式与普通尺寸并对齐到光标下方，再交给系统拖动
            def _restore_under_cursor() -> None:
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                dwmapi = ctypes.windll.dwmapi
                is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
                set_wnd_long = user32.SetWindowLongPtrW if is_64 else user32.SetWindowLongW
                set_wnd_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
                set_wnd_long.restype = ctypes.c_void_p
                orig_style = saved.get('style')
                if isinstance(orig_style, int) and orig_style:
                    set_wnd_long(hwnd, _GWL_STYLE, ctypes.c_void_p(orig_style & 0xFFFFFFFF))
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                _, _, width, height = saved['rect']
                new_x, new_y, w, h = _drag_restore_position(pt.x, pt.y, width, height)
                user32.SetWindowPos(
                    hwnd, 0, new_x, new_y, w, h,
                    _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
                )
                margins = _WinMargins(0, 0, 1, 0)
                extend_frame = dwmapi.DwmExtendFrameIntoClientArea
                extend_frame.argtypes = [wintypes.HWND, ctypes.POINTER(_WinMargins)]
                extend_frame.restype = ctypes.c_long
                extend_frame(hwnd, ctypes.byref(margins))

            _invoke_on_ui(window, _restore_under_cursor, async_=False)
            with _state_lock:
                _last_fullscreen = False
                _last_maximized = False
            _push_window_state(window, maximized=False, fullscreen=False)
    return _post_nc_lbuttondown(_HT_MAP['caption'])


def start_window_resize(edge: Any = 'top') -> Dict[str, Any]:
    """触发指定边缘/角的原生窗口缩放（用于顶边 6px 缩放热区）。"""
    key = str(edge or '').strip().lower()
    ht = _HT_MAP.get(key)
    if ht is None or key == 'caption':
        return {'success': False, 'error': f'不支持的缩放方向: {edge!r}', 'desktop': True}
    return _post_nc_lbuttondown(ht)


def minimize_window() -> Dict[str, Any]:
    """最小化当前桌面窗口（无边框集成顶栏使用）。"""
    window = _first_window()
    if window is None:
        return {'success': False, 'error': NO_WINDOW_ERROR, 'desktop': False}
    try:
        window.minimize()
    except Exception as e:
        log.error(f'[WindowState] 最小化窗口失败: {e}')
        return {'success': False, 'error': f'最小化窗口失败: {e}', 'desktop': True}
    return {'success': True, 'desktop': True}


def toggle_maximize_window() -> Dict[str, Any]:
    """在最大化与还原之间切换桌面窗口；若处于全屏态则先退出全屏。"""
    global _last_maximized, _last_fullscreen
    window = _first_window()
    if window is None:
        return {'success': False, 'error': NO_WINDOW_ERROR, 'desktop': False}
    try:
        hwnd = _windows_hwnd(window)
        if hwnd:
            with _state_lock:
                in_fs = hwnd in _saved_fullscreen_state
            if in_fs:
                set_fullscreen(False)
                zoomed = _win32_is_zoomed(hwnd)
                return {'success': True, 'maximized': zoomed, 'desktop': True}
            currently_maximized = _win32_is_zoomed(hwnd)
        else:
            with _state_lock:
                currently_maximized = _last_maximized
        target = not currently_maximized
        if target:
            window.maximize()
        else:
            window.restore()
        with _state_lock:
            _last_maximized = target
        return {'success': True, 'maximized': target, 'desktop': True}
    except Exception as e:
        log.error(f'[WindowState] 切换最大化失败: {e}')
        return {'success': False, 'error': f'切换最大化失败: {e}', 'desktop': True}


def close_window() -> Dict[str, Any]:
    """关闭当前桌面窗口。"""
    window = _first_window()
    if window is None:
        return {'success': False, 'error': NO_WINDOW_ERROR, 'desktop': False}
    try:
        window.destroy()
    except Exception as e:
        log.error(f'[WindowState] 关闭窗口失败: {e}')
        return {'success': False, 'error': f'关闭窗口失败: {e}', 'desktop': True}
    return {'success': True, 'desktop': True}


def _needs_toggle(window: Any, enabled: bool) -> bool:
    """目标态与当前态不一致时才需要切。

    读不到 `fullscreen` 属性时保守地切一次：静默不动会让用户点了按钮却没有任何
    反应，而多切一次至少还能看到窗口状态变化。
    """
    value = getattr(window, 'fullscreen', None)
    if isinstance(value, bool):
        return value is not enabled
    return True
