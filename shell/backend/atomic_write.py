"""同目录唯一临时文件 + ``os.replace`` 的原子字节写工具（纯标准库）。

为什么不用 ``tempfile.mkstemp`` 后直接替换：``mkstemp`` 固定以 ``0600`` 创建，替换后原本
按 umask（通常 ``0644``）可读的成图/缓存会变成仅属主可读。本模块用 ``os.open(..., 0o666)``
创建唯一临时文件，让内核按当前 umask 收窄权限；若目标已存在则保留其原权限位再替换。
临时文件名含随机后缀且以 ``O_EXCL`` 创建，同目录并发写同一目标不会互相覆盖；失败时
清理临时文件并向上抛，目标保持原内容。
"""

from __future__ import annotations

import os
import secrets
import stat
import time
from pathlib import Path

__all__ = ['atomic_write_bytes']


def _existing_mode(path: Path) -> int | None:
    try:
        info = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return stat.S_IMODE(info.st_mode)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """把 ``data`` 原子写入 ``path``：同目录唯一临时文件 + ``os.replace``。

    - 新文件：``os.open(..., 0o666)`` 由当前 umask 决定最终权限（常见 umask 022 → 0644）。
    - 已存在目标：保留原文件权限位；替换失败/写失败不改变旧目标并清理临时文件。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = _existing_mode(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
    fd: int | None = None
    tmp: Path | None = None
    for _ in range(100):
        candidate = path.parent / f'.{path.name}.{secrets.token_hex(8)}.tmp'
        try:
            fd = os.open(candidate, flags, 0o666)
        except FileExistsError:
            continue
        tmp = candidate
        break
    if fd is None or tmp is None:
        raise FileExistsError(f'无法为 {path} 创建唯一临时文件')
    try:
        handle = os.fdopen(fd, 'wb')
        fd = None
        with handle:
            handle.write(data)
        if mode is not None:
            os.chmod(tmp, mode)
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                # Windows 上并发替换同一目标时 MoveFileEx 可能短暂共享冲突，退避重试。
                if os.name != 'nt' or attempt == 19:
                    raise
                time.sleep(0.002 * (attempt + 1))
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            # Windows 上继承到只读权限的临时文件要先去掉只读位才允许删除；目标本身不动。
            if os.name == 'nt':
                try:
                    os.chmod(tmp, stat.S_IREAD | stat.S_IWRITE)
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        raise
