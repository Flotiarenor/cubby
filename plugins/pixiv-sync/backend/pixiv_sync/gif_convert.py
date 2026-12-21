"""GIF → 无损 WebP 转换：下载时转换与后续批量转换共用。

运行时只调用进程内 Rust 图像库的 ``gif_to_webp``（流式逐帧、保留 loop/时长与独立动画
输出上限）；成功字节经 `shell.backend.atomic_write.atomic_write_bytes` 写同目录唯一临时
文件后 `os.replace`，保留已有目标权限、新文件按 umask。库不可用、格式不支持、超限
或写盘失败都清理临时文件并返回 False，保留源 GIF。
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger(__name__)


def convert_gif_to_webp(src: Path, dst: Path) -> bool:
    """把 src 的 GIF 转成无损 WebP；动画保留帧时长与循环，失败不留下半截目标。"""
    try:
        from shell.backend import image_native
        from shell.backend.atomic_write import atomic_write_bytes
        converted = image_native.gif_to_webp(src)
        atomic_write_bytes(dst, converted.data)
        return True
    except Exception as exc:
        log.warning("[pixiv-sync] GIF 转 WebP 失败 %s: %s", src, exc)
        return False


def convert_downloaded_gif(src: Path) -> bool:
    """下载后转换：成功才删除原 GIF；失败保留 GIF。"""
    dst = src.with_suffix(".webp")
    if not src.exists():
        return False
    if convert_gif_to_webp(src, dst):
        try:
            src.unlink()
        except OSError as exc:
            log.warning("[pixiv-sync] 删除已转换 GIF 失败 %s: %s", src, exc)
        return True
    return False
