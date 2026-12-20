"""GIF → 无损 WebP 转换：下载时转换与后续批量转换共用。"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)


def _open_image():
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Pillow 不可用，无法转换 GIF") from exc
    return Image


def convert_gif_to_webp(src: Path, dst: Path) -> bool:
    """把 src 的 GIF 转成无损 WebP；动画保留帧时长与循环。失败不留下半截目标。"""
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        try:
            from shell.backend import image_native
        except ImportError:
            image_native = None
        if image_native is not None and image_native.available():
            converted = image_native.gif_to_webp(src)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(converted.data)
            os.replace(tmp, dst)
            return True
        Image = _open_image()
        with Image.open(src) as img:
            frames = []
            durations = []
            for index in range(getattr(img, "n_frames", 1)):
                img.seek(index)
                img.load()
                frames.append(img.convert("RGBA"))
                durations.append(int(img.info.get("duration") or 100))
            loop = int(img.info.get("loop", 0) or 0)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if len(frames) == 1:
            frames[0].save(tmp, format="WEBP", lossless=True, method=4, quality=100)
        else:
            frames[0].save(
                tmp, format="WEBP", save_all=True, append_images=frames[1:],
                duration=durations, loop=loop, lossless=True, method=4, quality=100,
            )
        os.replace(tmp, dst)
        return True
    except Exception as exc:
        log.warning("[pixiv-sync] GIF 转 WebP 失败 %s: %s", src, exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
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
