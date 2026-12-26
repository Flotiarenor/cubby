"""测试夹具专用的进程内图像 oracle（仅当真实 Rust 图像库不可用时安装）。

由测试子进程的临时 ``sitecustomize.py`` 调用；Pillow 只作为测试依赖来自
``requirements-dev.txt``。运行时模块本身不导入 Pillow，也不存在任何 Pillow 回退分支。
"""

from __future__ import annotations

import io
from typing import Any, Optional


def install_image_native_oracle() -> bool:
    """真实库不可用时，把 ``shell.backend.image_native`` 的常用查询替换成 Pillow 测试实现。"""
    from shell.backend import image_native

    if image_native.available():
        return False
    from PIL import Image

    def available() -> bool:
        return True

    def dimensions(path: Any) -> tuple[int, int]:
        try:
            with Image.open(path) as image:
                return image.size
        except Exception as exc:
            raise image_native.NativeImageError('dimensions', 2) from exc

    def thumbnail(
        path: Any, max_width: int, max_height: int, quality: int = 85,
        cancel: Any = None, max_decode_pixels: Optional[int] = None,
    ) -> Any:
        del quality, cancel, max_decode_pixels
        try:
            with Image.open(path) as image:
                image.thumbnail((int(max_width), int(max_height)))
                out = io.BytesIO()
                image.save(out, format='PNG')
                return image_native.NativeImage(
                    data=out.getvalue(), mime='image/png',
                    width=image.width, height=image.height, frames=1, format=2,
                )
        except Exception as exc:
            raise image_native.NativeImageError('thumbnail', 2) from exc

    def dhash(path: Any) -> int:
        try:
            with Image.open(path) as image:
                small = image.convert('L').resize((9, 8))
            pixels = list(small.getdata())
            value = 0
            for row in range(8):
                for col in range(8):
                    value <<= 1
                    if pixels[row * 9 + col] > pixels[row * 9 + col + 1]:
                        value |= 1
            return value
        except Exception as exc:
            raise image_native.NativeImageError('dhash', 2) from exc

    image_native.available = available  # type: ignore[assignment]
    image_native.dimensions = dimensions  # type: ignore[assignment]
    image_native.thumbnail = thumbnail  # type: ignore[assignment]
    image_native.dhash = dhash  # type: ignore[assignment]
    image_native.status = lambda: {'available': True, 'path': 'test-oracle', 'abi_version': 1}
    return True


__all__ = ['install_image_native_oracle']
