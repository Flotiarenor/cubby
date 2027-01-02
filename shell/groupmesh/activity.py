"""group-mesh 本机活动探测：前台应用、Steam 安装路径启发式与图标提取。

本模块只负责在本机采集自动展示的“当前活动”，供插件接口做本机展示；不含跨设备分发。
两个自动来源：识别到的 Steam 游戏（Windows 上枚举带可见顶层窗口的进程，从 exe 路径向上找
``steamapps\\common\\<installdir>`` 并读取命中库的 ``appmanifest``；前台是游戏时优先展示它，
否则展示仍在运行的游戏，Alt-Tab 后保持到进程退出），以及正在播放音乐的播放器（Windows 上经
系统媒体控制 SMTC 读取，只取播放中的会话，不取专辑/歌名）。其他前台应用默认不展示
（``activity=None`` 且 ``suppressed=True``），后续由用户手动选择。非 Windows 平台返回
``supported=False``。
"""

from __future__ import annotations

import base64
import copy
import ctypes
import hashlib
import importlib
import ntpath
import os
import re
import struct
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional

_MAX_CACHE_ENTRIES = 64

_ACF_PAIR_RE = re.compile(r'"([A-Za-z0-9_]+)"\s+"((?:[^"\\]|\\.)*)"')
_ACF_FIELDS = ('appid', 'name', 'installdir')
_MUSIC_APP_NAMES = {
    'cloudmusic': '网易云音乐',
    'qqmusic': 'QQ音乐',
    'kugou': '酷狗音乐',
    'kgmusic': '酷狗音乐',
    'applemusic': 'Apple Music',
    'itunes': 'iTunes',
    'spotify': 'Spotify',
    'kwmusic': '酷我音乐',
    'lwmusic': '酷我音乐',
    'sodamusic': '汽水音乐',
    'foobar2000': 'foobar2000',
    'aimp': 'AIMP',
    'aimp64': 'AIMP',
    'vlc': 'VLC',
    'musicbee': 'MusicBee',
}
_MUSIC_TITLE_SUFFIX_RE = re.compile(
    r'\s*[-–—]\s*(QQ音乐|网易云音乐|酷狗音乐|Apple Music|iTunes|云音乐|Spotify)\s*$'
)


def clean_music_title(title: str) -> str:
    """去掉播放器窗口标题末尾的软件名后缀，保留“歌名 - 歌手”主体。"""
    return _MUSIC_TITLE_SUFFIX_RE.sub('', title or '').strip()


def _app_id_for_exe(exe: str) -> str:
    """稳定短哈希来源标识；不把本机完整 exe 路径写进 app_id。"""
    digest = hashlib.sha256(exe.lower().encode('utf-8')).hexdigest()
    return 'app:' + digest[:16]


def format_elapsed(seconds: Any) -> str:
    """把秒数格式化成“X 小时 Y 分 / X 分 Y 秒 / Y 秒”；无法解析时返回空串。"""
    try:
        total = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return ''
    hours, remain = divmod(total, 3600)
    minutes, secs = divmod(remain, 60)
    if hours:
        return f'{hours} 小时 {minutes} 分'
    if minutes:
        return f'{minutes} 分 {secs} 秒'
    return f'{secs} 秒'


def parse_steam_exe_path(exe_path: str) -> Optional[Dict[str, str]]:
    """从 exe 路径向上找 ``steamapps\\common\\<installdir>``，返回库路径与安装目录名。

    只做字符串比较，不访问文件系统；Windows 路径按反斜杠分段、大小写不敏感。
    """
    if not exe_path:
        return None
    parts = exe_path.replace('/', '\\').split('\\')
    for index in range(len(parts) - 3, 0, -1):
        if parts[index].lower() != 'steamapps' or parts[index + 1].lower() != 'common':
            continue
        installdir = parts[index + 2]
        if not installdir:
            continue
        return {
            'steamapps': '\\'.join(parts[:index + 1]),
            'installdir': installdir,
        }
    return None


def parse_appmanifest(text: str) -> Dict[str, str]:
    """从 Steam 的 ``appmanifest_*.acf`` 文本中取出 appid / name / installdir。"""
    info: Dict[str, str] = {}
    for key, value in _ACF_PAIR_RE.findall(text):
        if key in _ACF_FIELDS and key not in info:
            info[key] = value.replace('\\\\', '\\').replace('\\"', '"')
    return info


def find_steam_game(steamapps_dir: Path, installdir: str) -> Optional[Dict[str, str]]:
    """在给定 ``steamapps`` 目录的清单里找到 installdir 对应的那一个。"""
    try:
        manifests = sorted(steamapps_dir.glob('appmanifest_*.acf'))
    except OSError:
        return None
    target = installdir.casefold()
    for manifest in manifests:
        try:
            text = manifest.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        info = parse_appmanifest(text)
        if str(info.get('installdir', '')).casefold() == target:
            return info
    return None


_STEAM_GAME_CACHE: Dict[str, Optional[Dict[str, Any]]] = {}


def detect_steam_game(exe_path: str) -> Optional[Dict[str, Any]]:
    """命中 Steam 库路径时返回 ``source/app_id/name``；否则返回 None（按 exe 路径缓存）。"""
    key = exe_path.lower()
    if key in _STEAM_GAME_CACHE:
        return _STEAM_GAME_CACHE[key]
    parsed = parse_steam_exe_path(exe_path)
    result: Optional[Dict[str, Any]] = None
    if parsed:
        manifest = find_steam_game(Path(parsed['steamapps']), parsed['installdir'])
        appid = str((manifest or {}).get('appid') or '')
        name = str((manifest or {}).get('name') or parsed['installdir'])
        result = {
            'source': 'steam',
            'app_id': 'steam:' + (appid or parsed['installdir']),
            'name': name,
        }
    if len(_STEAM_GAME_CACHE) >= _MAX_CACHE_ENTRIES:
        _STEAM_GAME_CACHE.clear()
    _STEAM_GAME_CACHE[key] = result
    return result


def encode_png_rgba(width: int, height: int, rgba: bytes) -> bytes:
    """把 RGBA 原始像素编码成 PNG（仅标准库，运行时禁止 Pillow）。"""
    stride = width * 4
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        rows.extend(rgba[y * stride:(y + 1) * stride])

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack('>I', len(data)) + tag + data
            + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    header = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    return (
        b'\x89PNG\r\n\x1a\n'
        + chunk(b'IHDR', header)
        + chunk(b'IDAT', zlib.compress(bytes(rows), 9))
        + chunk(b'IEND', b'')
    )


if sys.platform == 'win32':
    from ctypes import wintypes as _wt

    _user32 = ctypes.WinDLL('user32', use_last_error=True)
    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _shell32 = ctypes.WinDLL('shell32', use_last_error=True)
    _gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
    _version = ctypes.WinDLL('version', use_last_error=True)
    _WINDOWS_DIR = (os.environ.get('SYSTEMROOT') or 'C:\\Windows').lower().rstrip('\\') + '\\'

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = ctypes.c_void_p
    _user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(_wt.DWORD)]
    _user32.GetWindowThreadProcessId.restype = _wt.DWORD
    _user32.GetDC.argtypes = [ctypes.c_void_p]
    _user32.GetDC.restype = ctypes.c_void_p
    _user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _user32.DrawIconEx.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_int, _wt.UINT, ctypes.c_void_p, _wt.UINT,
    ]
    _user32.DrawIconEx.restype = _wt.BOOL
    _user32.DestroyIcon.argtypes = [ctypes.c_void_p]
    _user32.DestroyIcon.restype = _wt.BOOL
    _user32.EnumWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    _user32.IsWindowVisible.restype = _wt.BOOL
    _user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [ctypes.c_void_p, _wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int

    _kernel32.OpenProcess.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    _kernel32.OpenProcess.restype = ctypes.c_void_p
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = _wt.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, _wt.DWORD, _wt.LPWSTR, ctypes.POINTER(_wt.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = _wt.BOOL

    class _FILETIME(ctypes.Structure):
        _fields_ = [('dwLowDateTime', _wt.DWORD), ('dwHighDateTime', _wt.DWORD)]

    _kernel32.GetProcessTimes.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
    ]
    _kernel32.GetProcessTimes.restype = _wt.BOOL

    _version.GetFileVersionInfoSizeW.argtypes = [_wt.LPCWSTR, ctypes.POINTER(_wt.DWORD)]
    _version.GetFileVersionInfoSizeW.restype = _wt.DWORD
    _version.GetFileVersionInfoW.argtypes = [_wt.LPCWSTR, _wt.DWORD, _wt.DWORD, ctypes.c_void_p]
    _version.GetFileVersionInfoW.restype = _wt.BOOL
    _version.VerQueryValueW.argtypes = [
        ctypes.c_void_p, _wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(_wt.UINT),
    ]
    _version.VerQueryValueW.restype = _wt.BOOL

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', _wt.DWORD), ('cntUsage', _wt.DWORD), ('th32ProcessID', _wt.DWORD),
            ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', _wt.DWORD),
            ('cntThreads', _wt.DWORD), ('th32ParentProcessID', _wt.DWORD),
            ('pcPriClassBase', _wt.LONG), ('dwFlags', _wt.DWORD),
            ('szExeFile', _wt.WCHAR * 260),
        ]

    _kernel32.CreateToolhelp32Snapshot.argtypes = [_wt.DWORD, _wt.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    _kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _kernel32.Process32FirstW.restype = _wt.BOOL
    _kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _kernel32.Process32NextW.restype = _wt.BOOL

    _shell32.ExtractIconExW.argtypes = [
        _wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p), _wt.UINT,
    ]
    _shell32.ExtractIconExW.restype = _wt.UINT

    _gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    _gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
    _gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    _gdi32.DeleteDC.restype = _wt.BOOL
    _gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _gdi32.SelectObject.restype = ctypes.c_void_p
    _gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    _gdi32.DeleteObject.restype = _wt.BOOL

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ('biSize', _wt.DWORD), ('biWidth', _wt.LONG), ('biHeight', _wt.LONG),
            ('biPlanes', _wt.WORD), ('biBitCount', _wt.WORD), ('biCompression', _wt.DWORD),
            ('biSizeImage', _wt.DWORD), ('biXPelsPerMeter', _wt.LONG),
            ('biYPelsPerMeter', _wt.LONG), ('biClrUsed', _wt.DWORD),
            ('biClrImportant', _wt.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [('bmiHeader', _BITMAPINFOHEADER), ('bmiColors', _wt.DWORD * 3)]

    _gdi32.CreateDIBSection.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_BITMAPINFO), _wt.UINT,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, _wt.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = ctypes.c_void_p

    _icon_cache: Dict[str, Optional[str]] = {}
    _version_cache: Dict[str, Dict[str, str]] = {}

    def _process_identity(pid: int) -> Dict[str, Any]:
        """返回 ``exe`` 与 ``started_at``；权限不足时字段为空。"""
        result: Dict[str, Any] = {'exe': '', 'started_at': None}
        handle = _kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return result
        try:
            size = _wt.DWORD(32768)
            buf = ctypes.create_unicode_buffer(32768)
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                result['exe'] = buf.value
            created = _FILETIME()
            exited = _FILETIME()
            kernel_time = _FILETIME()
            user_time = _FILETIME()
            if _kernel32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited),
                ctypes.byref(kernel_time), ctypes.byref(user_time),
            ):
                ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
                result['started_at'] = ticks / 10_000_000 - 11644473600
        finally:
            _kernel32.CloseHandle(handle)
        return result

    def _version_strings(exe_path: str) -> Dict[str, str]:
        cached = _version_cache.get(exe_path)
        if cached is not None:
            return cached
        strings: Dict[str, str] = {}
        dummy = _wt.DWORD(0)
        size = _version.GetFileVersionInfoSizeW(exe_path, ctypes.byref(dummy))
        if size:
            buf = ctypes.create_string_buffer(size)
            if _version.GetFileVersionInfoW(exe_path, 0, size, buf):
                pointer = ctypes.c_void_p()
                length = _wt.UINT(0)
                ok = _version.VerQueryValueW(
                    buf, '\\VarFileInfo\\Translation', ctypes.byref(pointer), ctypes.byref(length),
                )
                if ok and pointer.value and length.value >= 4:
                    words = (_wt.WORD * (length.value // 2)).from_address(pointer.value)
                    lang, codepage = words[0], words[1]
                    for key in ('FileDescription', 'ProductName'):
                        value_ptr = ctypes.c_void_p()
                        value_len = _wt.UINT(0)
                        query = '\\StringFileInfo\\%04x%04x\\%s' % (lang, codepage, key)
                        if _version.VerQueryValueW(
                            buf, query, ctypes.byref(value_ptr), ctypes.byref(value_len),
                        ) and value_ptr.value:
                            strings[key] = ctypes.wstring_at(value_ptr.value)
        if len(_version_cache) >= _MAX_CACHE_ENTRIES:
            _version_cache.clear()
        _version_cache[exe_path] = strings
        return strings

    def _visible_window_pids() -> set[int]:
        pids: set[int] = set()
        callback_type = ctypes.WINFUNCTYPE(_wt.BOOL, ctypes.c_void_p, ctypes.c_void_p)

        def collect(hwnd: int, _lparam: int) -> bool:
            if _user32.IsWindowVisible(hwnd):
                pid = _wt.DWORD(0)
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value:
                    pids.add(int(pid.value))
            return True

        callback = callback_type(collect)
        _user32.EnumWindows(callback, 0)
        return pids

    def _running_steam_games() -> List[Dict[str, Any]]:
        """枚举拥有可见顶层窗口、且 exe 位于 Steam 库的进程，按账号 app_id 去重。"""
        window_pids = _visible_window_pids()
        if not window_pids:
            return []
        snapshot = _kernel32.CreateToolhelp32Snapshot(0x2, 0)
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return []
        games: Dict[str, Dict[str, Any]] = {}
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                pid = int(entry.th32ProcessID)
                if pid in window_pids:
                    identity = _process_identity(pid)
                    exe = str(identity.get('exe') or '')
                    steam = detect_steam_game(exe) if exe else None
                    if steam:
                        started = identity.get('started_at')
                        started_at = float(started) if isinstance(started, (int, float)) else time.time()
                        app_id = str(steam['app_id'])
                        known = games.get(app_id)
                        if known is None:
                            games[app_id] = {'steam': steam, 'exe': exe, 'started_at': started_at}
                        else:
                            known['started_at'] = min(float(known['started_at']), started_at)
                ok = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(snapshot)
        return list(games.values())

    def _icon_data_url(exe_path: str, size: int = 48) -> Optional[str]:
        if exe_path in _icon_cache:
            return _icon_cache[exe_path]
        result: Optional[str] = None
        large = ctypes.c_void_p()
        count = _shell32.ExtractIconExW(exe_path, 0, ctypes.byref(large), None, 1)
        if (
            count != 0xFFFFFFFF
            and count > 0
            and large.value
            and large.value != 0xFFFFFFFF
        ):
            try:
                screen = _user32.GetDC(None)
                hdc = _gdi32.CreateCompatibleDC(screen)
                if screen:
                    _user32.ReleaseDC(None, screen)
                if hdc:
                    try:
                        bmi = _BITMAPINFO()
                        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                        bmi.bmiHeader.biWidth = size
                        bmi.bmiHeader.biHeight = -size
                        bmi.bmiHeader.biPlanes = 1
                        bmi.bmiHeader.biBitCount = 32
                        bmi.bmiHeader.biCompression = 0
                        bits = ctypes.c_void_p()
                        bitmap = _gdi32.CreateDIBSection(
                            hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0,
                        )
                        if bitmap and bits.value:
                            old = _gdi32.SelectObject(hdc, bitmap)
                            try:
                                _user32.DrawIconEx(hdc, 0, 0, large, size, size, 0, None, 0x0003)
                                raw = ctypes.string_at(bits.value, size * size * 4)
                            finally:
                                _gdi32.SelectObject(hdc, old)
                                _gdi32.DeleteObject(bitmap)
                            rgba = bytearray(size * size * 4)
                            has_alpha = False
                            for offset in range(0, len(raw), 4):
                                blue, green, red, alpha = raw[offset:offset + 4]
                                rgba[offset] = red
                                rgba[offset + 1] = green
                                rgba[offset + 2] = blue
                                rgba[offset + 3] = alpha
                                has_alpha = has_alpha or bool(alpha)
                            if not has_alpha:
                                for offset in range(3, len(rgba), 4):
                                    rgba[offset] = 255
                            png = encode_png_rgba(size, size, bytes(rgba))
                            result = 'data:image/png;base64,' + base64.b64encode(png).decode('ascii')
                    finally:
                        _gdi32.DeleteDC(hdc)
            finally:
                _user32.DestroyIcon(large)
        if len(_icon_cache) >= _MAX_CACHE_ENTRIES:
            _icon_cache.clear()
        _icon_cache[exe_path] = result
        return result

    def _all_process_exes() -> List[str]:
        snapshot = _kernel32.CreateToolhelp32Snapshot(0x2, 0)
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return []
        seen: Dict[str, str] = {}
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                identity = _process_identity(int(entry.th32ProcessID))
                exe = str(identity.get('exe') or '')
                if exe:
                    seen.setdefault(exe.lower(), exe)
                ok = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(snapshot)
        return list(seen.values())

    def _resolve_music_exe(aumid: str) -> str:
        raw = aumid.strip()
        if not raw or '!' in raw:
            return ''
        if raw.lower().endswith('.exe') and ('\\' in raw or ':' in raw):
            return raw
        base = ntpath.basename(raw.replace('/', '\\')).lower()
        candidates = [base if base.endswith('.exe') else base + '.exe']
        low = raw.lower()
        for token in _MUSIC_APP_NAMES:
            if token in low:
                candidates.append(token + '.exe')
        for exe in _all_process_exes():
            if ntpath.basename(exe).lower() in candidates:
                return exe
        return ''

    def _music_display_name(aumid: str, exe: str) -> str:
        stem = ntpath.splitext(ntpath.basename(exe))[0] if exe else ''
        key = stem.lower()
        low = aumid.lower()
        for token, label in _MUSIC_APP_NAMES.items():
            if key == token or token in low:
                return label
        if exe:
            strings = _version_strings(exe)
            described = strings.get('FileDescription') or strings.get('ProductName') or ''
            if described:
                return described
        if stem:
            return stem
        if '!' in aumid:
            tail = aumid.split('!')[-1]
            if tail:
                return tail
        return aumid or '音乐'

    def _window_title_for_pid(pid: int) -> str:
        titles: List[str] = []
        callback_type = ctypes.WINFUNCTYPE(_wt.BOOL, ctypes.c_void_p, ctypes.c_void_p)

        def collect(hwnd: int, _lparam: int) -> bool:
            if not _user32.IsWindowVisible(hwnd):
                return True
            owner = _wt.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value != pid:
                return True
            length = _user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            _user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value:
                titles.append(buf.value)
            return True

        callback = callback_type(collect)
        _user32.EnumWindows(callback, 0)
        return max(titles, key=len) if titles else ''

    def _wasapi_active_processes() -> List[Dict[str, Any]]:
        """经 WASAPI 找正在实际输出声音的进程：会话 Active 且峰值不为零。"""
        try:
            from pycaw.api.endpointvolume import IAudioMeterInformation
            from pycaw.pycaw import AudioUtilities
        except Exception:
            return []
        try:
            sessions = AudioUtilities.GetAllSessions()
        except Exception:
            return []
        result: List[Dict[str, Any]] = []
        for session in sessions:
            proc = session.Process
            if proc is None:
                continue
            try:
                if int(session.State) != 1:
                    continue
                meter = session._ctl.QueryInterface(IAudioMeterInformation)
                peak = 0.0
                for _ in range(4):
                    value = float(meter.GetPeakValue())
                    if value > peak:
                        peak = value
                    if peak > 0.001:
                        break
                    time.sleep(0.03)
                if peak <= 0.001:
                    continue
                pid = int(proc.pid)
                exe = str(_process_identity(pid).get('exe') or '')
                if not exe:
                    try:
                        exe = str(proc.exe() or '')
                    except Exception:
                        exe = ''
                result.append({
                    'pid': pid,
                    'exe': exe,
                    'name': str(proc.name() or '') if not exe else '',
                })
            except Exception:
                continue
        return result

    def _wasapi_music_activities() -> List[Dict[str, Any]]:
        """已知音乐软件 + WASAPI 正在出声：覆盖网易云/QQ/酷狗/Apple Music 等未开 SMTC 的情况。"""
        found: Dict[str, Dict[str, Any]] = {}
        for item in _wasapi_active_processes():
            exe = str(item.get('exe') or '')
            name = str(item.get('name') or ntpath.basename(exe))
            stem = ntpath.splitext(ntpath.basename(name or exe))[0].lower()
            label = _MUSIC_APP_NAMES.get(stem)
            if not label:
                continue
            app_id = 'music:' + ((ntpath.basename(exe).lower() if exe else stem + '.exe'))
            if app_id in found:
                continue
            title = clean_music_title(_window_title_for_pid(int(item['pid'])))
            # 酷狗的窗口标题是“歌手 - 歌名”，统一成与 SMTC 一致的“歌名 - 歌手”。
            if stem in ('kugou', 'kgmusic') and ' - ' in title:
                artist_part, song_part = title.split(' - ', 1)
                title = song_part + ' - ' + artist_part
            activity: Dict[str, Any] = {
                'kind': 'music',
                'source': 'wasapi',
                'app_id': app_id,
                'name': label,
                'icon': _icon_data_url(exe) if exe and ntpath.isabs(exe) else None,
                'playing': True,
            }
            if title:
                activity['title'] = title
            found[app_id] = activity
        return list(found.values())

    def _app_display_name(exe: str) -> str:
        stem = ntpath.splitext(ntpath.basename(exe))[0]
        strings = _version_strings(exe)
        return strings.get('FileDescription') or strings.get('ProductName') or stem

    def _window_apps(now: float) -> List[Dict[str, Any]]:
        found: Dict[str, Dict[str, Any]] = {}
        callback_type = ctypes.WINFUNCTYPE(_wt.BOOL, ctypes.c_void_p, ctypes.c_void_p)

        def collect(hwnd: int, _lparam: int) -> bool:
            if not _user32.IsWindowVisible(hwnd) or _user32.GetWindowTextLengthW(hwnd) <= 0:
                return True
            pid = _wt.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                return True
            identity = _process_identity(int(pid.value))
            exe = str(identity.get('exe') or '')
            if not exe or exe.lower() in found:
                return True
            if exe.lower().startswith(_WINDOWS_DIR):
                return True
            if detect_steam_game(exe):
                return True
            if ntpath.splitext(ntpath.basename(exe))[0].lower() in _MUSIC_APP_NAMES:
                return True
            started = identity.get('started_at')
            started_at = float(started) if isinstance(started, (int, float)) else now
            found[exe.lower()] = {
                'kind': 'app',
                'source': 'manual',
                'app_id': _app_id_for_exe(exe),
                'name': _app_display_name(exe),
                'started_at': started_at,
                'elapsed_seconds': max(0, int(now - started_at)),
                'icon': _icon_data_url(exe),
            }
            return True

        callback = callback_type(collect)
        _user32.EnumWindows(callback, 0)
        return sorted(found.values(), key=lambda item: -float(item['started_at']))

    def _game_activity(steam: Dict[str, Any], exe: str, started_at: Any, now: float) -> Dict[str, Any]:
        started = float(started_at) if isinstance(started_at, (int, float)) else now
        return {
            'kind': 'game',
            'source': 'steam',
            'app_id': str(steam['app_id']),
            'name': str(steam['name']),
            'started_at': started,
            'elapsed_seconds': max(0, int(now - started)),
            'icon': _icon_data_url(exe),
        }

    def _game_activities(now: float) -> List[Dict[str, Any]]:
        hwnd = _user32.GetForegroundWindow()
        fg_exe = ''
        fg_started: Any = None
        if hwnd:
            pid = _wt.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value:
                identity = _process_identity(int(pid.value))
                fg_exe = str(identity.get('exe') or '')
                fg_started = identity.get('started_at')
        activities: List[Dict[str, Any]] = []
        seen: set[str] = set()
        fg_steam = detect_steam_game(fg_exe) if fg_exe else None
        if fg_steam:
            activities.append(_game_activity(fg_steam, fg_exe, fg_started, now))
            seen.add(str(fg_steam['app_id']))
        for item in sorted(_running_steam_games(), key=lambda entry: -float(entry['started_at'])):
            app_id = str(item['steam']['app_id'])
            if app_id in seen:
                continue
            seen.add(app_id)
            activities.append(_game_activity(item['steam'], str(item['exe']), item['started_at'], now))
        return activities

    def _read_smtc_sessions() -> List[Dict[str, Any]]:
        try:
            import asyncio
            control = importlib.import_module('winrt.windows.media.control')
        except Exception:
            return []
        playing_status = 4  # GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING

        async def read_all() -> List[Dict[str, Any]]:
            result: List[Dict[str, Any]] = []
            try:
                manager_cls = control.GlobalSystemMediaTransportControlsSessionManager
                manager = await manager_cls.request_async()
                sessions: List[Any] = []
                current = manager.get_current_session()
                if current is not None:
                    sessions.append(current)
                for session in manager.get_sessions():
                    if session is not current:
                        sessions.append(session)
                for session in sessions:
                    try:
                        info = session.get_playback_info()
                        status = int(info.playback_status)
                        aumid = str(session.source_app_user_model_id or '')
                        title = ''
                        artist = ''
                        if status == playing_status:
                            try:
                                props = await session.try_get_media_properties_async()
                                if props is not None:
                                    title = str(props.title or '')
                                    artist = str(props.artist or '')
                            except Exception:
                                pass
                        result.append({'aumid': aumid, 'status': status, 'title': title, 'artist': artist})
                    except Exception:
                        continue
            except Exception:
                return []
            return result

        try:
            return asyncio.run(read_all())
        except Exception:
            return []

    def _music_activities() -> List[Dict[str, Any]]:
        activities: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for entry in _read_smtc_sessions():
            aumid = str(entry.get('aumid') or '')
            if not aumid:
                continue
            exe = _resolve_music_exe(aumid)
            name = _music_display_name(aumid, exe)
            app_key = ntpath.basename(exe).lower() if exe else aumid.lower()
            app_id = 'music:' + app_key
            if app_id in seen:
                continue
            seen.add(app_id)
            activity: Dict[str, Any] = {
                'kind': 'music',
                'source': 'smtc',
                'app_id': app_id,
                'name': name,
                'icon': _icon_data_url(exe) if exe else None,
                'playing': int(entry.get('status') or 0) == 4,
            }
            if entry.get('title'):
                activity['title'] = str(entry['title'])
            if entry.get('artist'):
                activity['artist'] = str(entry['artist'])
            activities.append(activity)
        # SMTC 没有会话的已知音乐软件，用 WASAPI 是否真的在出声兜底（不依赖播放器的 SMTC 开关）。
        for item in _wasapi_music_activities():
            app_id = str(item.get('app_id') or '')
            if not app_id or app_id in seen:
                continue
            seen.add(app_id)
            activities.append(item)
        activities.sort(key=lambda item: not bool(item.get('playing')))
        return activities

    def _probe_activity_candidates() -> Dict[str, Any]:
        now = time.time()
        return {
            'success': True,
            'supported': True,
            'games': _game_activities(now),
            'music': _music_activities(),
            'apps': _window_apps(now),
        }
else:
    def _probe_activity_candidates() -> Dict[str, Any]:
        return {'success': True, 'supported': False, 'games': [], 'music': [], 'apps': []}


ACTIVITY_CACHE_TTL_SECONDS = 4.0
_activity_cache_lock = threading.Lock()
_activity_cache: Dict[str, Any] = {
    'state': None,
    'updated_at': 0.0,
    'refreshing': False,
}


def _empty_activity_candidates() -> Dict[str, Any]:
    return {
        'success': True,
        'supported': sys.platform == 'win32',
        'games': [],
        'music': [],
        'apps': [],
    }


def _refresh_activity_candidates_cache() -> None:
    try:
        state = _probe_activity_candidates()
        if not isinstance(state, dict):
            state = _empty_activity_candidates()
    except Exception:
        state = _empty_activity_candidates()
    with _activity_cache_lock:
        _activity_cache['state'] = state
        _activity_cache['updated_at'] = time.monotonic()
        _activity_cache['refreshing'] = False


def _cached_activity_candidates() -> Dict[str, Any]:
    now = time.monotonic()
    trigger_refresh = False
    with _activity_cache_lock:
        state = _activity_cache.get('state')
        updated_at = float(_activity_cache.get('updated_at') or 0.0)
        stale = state is None or (now - updated_at) >= ACTIVITY_CACHE_TTL_SECONDS
        if stale and not _activity_cache.get('refreshing'):
            _activity_cache['refreshing'] = True
            trigger_refresh = True
    if trigger_refresh:
        try:
            threading.Thread(
                target=_refresh_activity_candidates_cache,
                name='group-mesh-activity-refresh',
                daemon=True,
            ).start()
        except Exception:
            with _activity_cache_lock:
                _activity_cache['refreshing'] = False
    if isinstance(state, dict):
        return copy.deepcopy(state)
    return _empty_activity_candidates()


def probe_foreground() -> Dict[str, Any]:
    """读取自动展示快照：只返回识别到的 Steam 游戏；其他前台应用默认不展示。"""
    state = _cached_activity_candidates()
    if not state.get('supported'):
        return {'success': True, 'supported': False, 'activity': None}
    games = [
        item for item in (state.get('games') or [])
        if isinstance(item, dict)
    ]
    if games:
        return {'success': True, 'supported': True, 'activity': copy.deepcopy(games[0])}
    return {'success': True, 'supported': True, 'activity': None, 'suppressed': True}


def probe_music() -> Dict[str, Any]:
    """读取正在播放音乐的播放器（Windows 经 SMTC）；暂停/停止不算在听。"""
    state = _cached_activity_candidates()
    if not state.get('supported'):
        return {'success': True, 'supported': False, 'activity': None}
    for item in state.get('music') or []:
        if isinstance(item, dict) and item.get('playing'):
            chosen = copy.deepcopy(item)
            chosen.pop('playing', None)
            return {'success': True, 'supported': True, 'activity': chosen}
    return {'success': True, 'supported': True, 'activity': None}


def probe_activity_candidates() -> Dict[str, Any]:
    """返回可自动展示或供设置下拉框选择的候选：游戏、音乐软件、其它有可见窗口的应用。"""
    return _cached_activity_candidates()
