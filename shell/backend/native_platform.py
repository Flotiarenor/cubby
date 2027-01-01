"""平台键与仓库内原生二进制相对路径的唯一实现（纯标准库）。

为什么单独一个模块
------------------
原生 sidecar 与伴生进程的二进制按平台键放在 ``native/bin/<platform-key>/`` 下。消费者
需要同一份映射：壳侧进程管理（定位内核与网络进程）、发布构建收集（把二进制收进安装树）、
``tools/build_native.py``（构建输出目录）与 ``tools/check_build_tree.py``（产物断言）。
每个消费者各写一份映射，改一个平台时总有一处漏改；而主机上的映射结果并不由
"当前目录里能找到哪个二进制"决定，不能靠文件系统兜底。

为什么放在 ``shell/backend`` 而不是 ``tools/``
-------------------------------------------
冻结产物里没有 ``tools/``；壳侧的定位逻辑需要这份映射，因此实现必须随包进入
``shell/backend``。其余消费者按文件路径加载它（各自以 ``__file__`` 推算仓库根），
不 import ``shell.backend`` 包，避免为一份常量表拉起整个后端包。

本模块只依赖标准库，不 import ``shell.backend`` 的其它模块。

导出的名字
----------
- :class:`PlatformKeyError`：当前平台组合不支持原生内核，或传入的平台键未知。
- :func:`platform_key`：当前环境的平台键；不支持时抛 :class:`PlatformKeyError`。
- :func:`kernel_relative_path`：平台键 → 仓库内内核二进制的相对路径（POSIX 形式，
  相对仓库根）。未知键抛 :class:`PlatformKeyError`，不猜测目录名。
- :func:`image_library_relative_path`：平台键 → 随包分发的进程内图像库
  （``cubby_image_ffi.dll`` / ``libcubby_image_ffi.so``）相对仓库根的路径，与内核同目录。
- :func:`mesh_agent_relative_path`：平台键 → 用户态伴生进程 ``cubby-mesh-agent(.exe)``
  相对仓库根的路径。
- :func:`netd_relative_path`：平台键 → 特权网络守护进程 ``cubby-netd(.exe)`` 相对仓库根
  的路径。
- :func:`wintun_relative_path`：平台键 → Windows 虚拟网卡驱动 ``wintun.dll`` 相对仓库根
  的路径；非 Windows 平台返回 ``None``。
"""

from __future__ import annotations

import platform
import sys

__all__ = [
    'PlatformKeyError',
    'image_library_relative_path',
    'kernel_relative_path',
    'mesh_agent_relative_path',
    'netd_relative_path',
    'platform_key',
    'wintun_relative_path',
]

_WINDOWS_KEY = 'windows-x86_64'
_LINUX_KEY = 'linux-x86_64'

#: 平台键 → 仓库内相对路径（POSIX 形式）。Windows 二进制带 `.exe`，Linux 不带。
_RELATIVE_PATHS = {
    _WINDOWS_KEY: 'native/bin/windows-x86_64/cubby-kernel.exe',
    _LINUX_KEY: 'native/bin/linux-x86_64/cubby-kernel',
}

#: 平台键 → 进程内 Rust 图像库宿主动态库（与内核同目录，便于打包与运行期同目录加载）。
_IMAGE_RELATIVE_PATHS = {
    _WINDOWS_KEY: 'native/bin/windows-x86_64/cubby_image_ffi.dll',
    _LINUX_KEY: 'native/bin/linux-x86_64/libcubby_image_ffi.so',
}

#: 平台键 → 用户态伴生进程相对路径。
_MESH_AGENT_RELATIVE_PATHS = {
    _WINDOWS_KEY: 'native/bin/windows-x86_64/cubby-mesh-agent.exe',
    _LINUX_KEY: 'native/bin/linux-x86_64/cubby-mesh-agent',
}

#: 平台键 → 特权网络守护进程相对路径。
_NETD_RELATIVE_PATHS = {
    _WINDOWS_KEY: 'native/bin/windows-x86_64/cubby-netd.exe',
    _LINUX_KEY: 'native/bin/linux-x86_64/cubby-netd',
}

#: 平台键 → Windows 虚拟网卡驱动相对路径；非 Windows 不需要，显式返回 None。
_WINTUN_RELATIVE_PATHS: dict[str, str | None] = {
    _WINDOWS_KEY: 'native/bin/windows-x86_64/wintun.dll',
    _LINUX_KEY: None,
}


class PlatformKeyError(RuntimeError):
    """不支持的原生内核平台组合，或未知的平台键。"""


def platform_key() -> str:
    """返回当前运行环境的平台键。

    映射只有两条：``sys.platform == 'win32'`` 加 ``AMD64``/``x86_64`` → ``windows-x86_64``；
    ``sys.platform`` 以 ``linux`` 开头加 ``x86_64`` → ``linux-x86_64``。其他组合抛
    :class:`PlatformKeyError`，调用方各自决定失败语义（壳侧归入 ``missing``，构建
    入口非 0 退出）。
    """
    machine = platform.machine().strip().lower()
    if sys.platform == 'win32' and machine in ('amd64', 'x86_64'):
        return _WINDOWS_KEY
    if sys.platform.startswith('linux') and machine in ('x86_64', 'amd64'):
        return _LINUX_KEY
    raise PlatformKeyError(f'不支持的原生内核平台: {sys.platform}/{machine or "unknown"}')


def kernel_relative_path(key: str) -> str:
    """把平台键映射为仓库内内核二进制的相对路径（POSIX 形式，相对仓库根）。

    ``windows-x86_64`` → ``native/bin/windows-x86_64/cubby-kernel.exe``；
    ``linux-x86_64`` → ``native/bin/linux-x86_64/cubby-kernel``。未知键抛
    :class:`PlatformKeyError`：宁可报错，也不要拼出一个没人构建过的目录名。
    """
    try:
        return _RELATIVE_PATHS[key]
    except KeyError:
        raise PlatformKeyError(f'未知的原生内核平台键: {key!r}') from None


def image_library_relative_path(key: str) -> str:
    """把平台键映射为随包分发的进程内图像库相对路径（POSIX 形式，相对仓库根）。

    ``windows-x86_64`` → ``native/bin/windows-x86_64/cubby_image_ffi.dll``；
    ``linux-x86_64`` → ``native/bin/linux-x86_64/libcubby_image_ffi.so``。未知键抛
    :class:`PlatformKeyError`。
    """
    try:
        return _IMAGE_RELATIVE_PATHS[key]
    except KeyError:
        raise PlatformKeyError(f'未知的原生内核平台键: {key!r}') from None


def mesh_agent_relative_path(key: str) -> str:
    """把平台键映射为用户态网络伴生进程相对路径（POSIX 形式，相对仓库根）。

    ``windows-x86_64`` → ``native/bin/windows-x86_64/cubby-mesh-agent.exe``；
    ``linux-x86_64`` → ``native/bin/linux-x86_64/cubby-mesh-agent``。未知键抛
    :class:`PlatformKeyError`。
    """
    try:
        return _MESH_AGENT_RELATIVE_PATHS[key]
    except KeyError:
        raise PlatformKeyError(f'未知的原生内核平台键: {key!r}') from None


def netd_relative_path(key: str) -> str:
    """把平台键映射为网络守护进程相对路径（POSIX 形式，相对仓库根）。

    ``windows-x86_64`` → ``native/bin/windows-x86_64/cubby-netd.exe``；
    ``linux-x86_64`` → ``native/bin/linux-x86_64/cubby-netd``。未知键抛
    :class:`PlatformKeyError`。
    """
    try:
        return _NETD_RELATIVE_PATHS[key]
    except KeyError:
        raise PlatformKeyError(f'未知的原生内核平台键: {key!r}') from None


def wintun_relative_path(key: str) -> str | None:
    """把平台键映射为 Windows 虚拟网卡驱动相对路径（POSIX 形式，相对仓库根）。

    ``windows-x86_64`` → ``native/bin/windows-x86_64/wintun.dll``；``linux-x86_64``
    不需要该驱动，返回 ``None``。未知键抛 :class:`PlatformKeyError`。
    """
    try:
        return _WINTUN_RELATIVE_PATHS[key]
    except KeyError:
        raise PlatformKeyError(f'未知的原生内核平台键: {key!r}') from None
