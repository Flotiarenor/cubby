"""进程内 Rust 图像库的 Python 入口。

Android 通过 Chaquopy 的 ctypes 直接加载 APK 里的 ``libcubby_image.so``。
桌面开发和测试可用 ``CUBBY_IMAGE_LIBRARY`` 指向主机动态库。本模块只封装
C ABI 的所有权、错误码与输入编码，不理解插件业务。
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
from dataclasses import dataclass
from typing import Any, Optional, Sequence

OK = 0
GALLERY_MAX_DECODE_PIXELS = 64_000_000
ERR_NAMES = {
    0: "ok",
    1: "unsupported",
    2: "invalid_image",
    3: "too_large",
    4: "io",
    5: "cancelled",
    6: "internal",
    7: "invalid_argument",
}


class NativeImageError(RuntimeError):
    def __init__(self, operation: str, code: int) -> None:
        self.operation = operation
        self.code = int(code)
        self.status = ERR_NAMES.get(self.code, f"unknown_{self.code}")
        super().__init__(f"native image {operation} failed: {self.status} ({self.code})")


class NativeImageUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class NativeImage:
    data: bytes
    mime: str
    width: int
    height: int
    frames: int
    format: int


class CubbyImageLimits(ctypes.Structure):
    _fields_ = [
        ("max_side", ctypes.c_uint32),
        ("max_animation_frames", ctypes.c_uint32),
        ("max_decode_pixels", ctypes.c_uint64),
        ("max_file_bytes", ctypes.c_uint64),
        ("max_thumbnail_output_bytes", ctypes.c_uint64),
        ("max_strip_output_bytes", ctypes.c_uint64),
        ("max_animation_total_pixels", ctypes.c_uint64),
        ("max_animation_output_bytes", ctypes.c_uint64),
        ("max_animation_frame_bytes", ctypes.c_uint64),
    ]


class CubbyImageBuffer(ctypes.Structure):
    _fields_ = [
        ("data", ctypes.POINTER(ctypes.c_uint8)),
        ("len", ctypes.c_size_t),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("frames", ctypes.c_uint32),
        ("format", ctypes.c_uint32),
        ("mime", ctypes.c_char_p),
    ]


class _CubbyImageCancel(ctypes.Structure):
    pass


def _status_name(code: int) -> str:
    return ERR_NAMES.get(int(code), f"unknown_{int(code)}")


def _default_library_candidates() -> list[str]:
    configured = os.environ.get("CUBBY_IMAGE_LIBRARY", "").strip()
    if configured:
        return [configured]
    if sys.platform.startswith("linux"):
        return ["libcubby_image.so", "libcubby_image_ffi.so"]
    if sys.platform == "win32":
        return ["cubby_image_ffi.dll", "cubby_image.dll"]
    if sys.platform == "darwin":
        return ["libcubby_image.dylib", "libcubby_image_ffi.dylib"]
    return ["libcubby_image.so"]


class _Library:
    def __init__(self, path: str) -> None:
        self.path = path
        self.cdll = ctypes.CDLL(path)
        self._bind()
        version = int(self.cdll.cubby_image_abi_version())
        if version != 1:
            raise NativeImageUnavailable(f"不支持的 cubby_image ABI {version}: {path}")
        self.abi_version = version

    def _bind(self) -> None:
        c = self.cdll
        c.cubby_image_abi_version.argtypes = []
        c.cubby_image_abi_version.restype = ctypes.c_uint32
        c.cubby_image_default_limits.argtypes = [ctypes.POINTER(CubbyImageLimits)]
        c.cubby_image_default_limits.restype = ctypes.c_int32
        c.cubby_image_cancel_create.argtypes = []
        c.cubby_image_cancel_create.restype = ctypes.POINTER(_CubbyImageCancel)
        c.cubby_image_cancel_trigger.argtypes = [ctypes.POINTER(_CubbyImageCancel)]
        c.cubby_image_cancel_trigger.restype = None
        c.cubby_image_cancel_free.argtypes = [ctypes.POINTER(_CubbyImageCancel)]
        c.cubby_image_cancel_free.restype = None
        c.cubby_image_buffer_free.argtypes = [ctypes.POINTER(CubbyImageBuffer)]
        c.cubby_image_buffer_free.restype = None

        c.cubby_image_thumbnail.argtypes = [
            ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint8,
            ctypes.POINTER(CubbyImageLimits), ctypes.POINTER(_CubbyImageCancel),
            ctypes.POINTER(CubbyImageBuffer),
        ]
        c.cubby_image_thumbnail.restype = ctypes.c_int32
        c.cubby_image_dimensions.argtypes = [
            ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(CubbyImageLimits),
        ]
        c.cubby_image_dimensions.restype = ctypes.c_int32
        c.cubby_image_dhash.argtypes = [
            ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint64),
            ctypes.POINTER(CubbyImageLimits), ctypes.POINTER(_CubbyImageCancel),
        ]
        c.cubby_image_dhash.restype = ctypes.c_int32
        c.cubby_image_gif_to_webp.argtypes = [
            ctypes.c_char_p, ctypes.POINTER(CubbyImageLimits),
            ctypes.POINTER(_CubbyImageCancel), ctypes.POINTER(CubbyImageBuffer),
        ]
        c.cubby_image_gif_to_webp.restype = ctypes.c_int32
        c.cubby_image_ugoira_to_webp.argtypes = [
            ctypes.POINTER(ctypes.c_char_p), ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_float, ctypes.c_int32,
            ctypes.POINTER(CubbyImageLimits), ctypes.POINTER(_CubbyImageCancel),
            ctypes.POINTER(CubbyImageBuffer),
        ]
        c.cubby_image_ugoira_to_webp.restype = ctypes.c_int32
        c.cubby_image_reorder_strips.argtypes = [
            ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t, ctypes.c_uint32,
            ctypes.c_uint8, ctypes.POINTER(CubbyImageLimits),
            ctypes.POINTER(_CubbyImageCancel), ctypes.POINTER(CubbyImageBuffer),
        ]
        c.cubby_image_reorder_strips.restype = ctypes.c_int32


_lock = threading.Lock()
_library: Optional[_Library] = None
_load_error: Optional[str] = None
_loaded = False


def _get_library() -> Optional[_Library]:
    global _library, _load_error, _loaded
    if _loaded:
        return _library
    with _lock:
        if _loaded:
            return _library
        errors: list[str] = []
        for candidate in _default_library_candidates():
            try:
                _library = _Library(candidate)
                _load_error = None
                break
            except Exception as error:
                errors.append(f"{candidate}: {error}")
        else:
            _library = None
            _load_error = "；".join(errors) or "没有可用的 cubby_image 动态库"
        _loaded = True
        return _library


def reload(library_path: Optional[str] = None) -> bool:
    """测试用：重新读取环境变量或指定路径，不释放进程已加载的旧库。"""
    global _library, _load_error, _loaded
    with _lock:
        _loaded = False
        _library = None
        _load_error = None
        if library_path:
            os.environ["CUBBY_IMAGE_LIBRARY"] = library_path
        _loaded = False
    return _get_library() is not None


def available() -> bool:
    return _get_library() is not None


def status() -> dict[str, Any]:
    library = _get_library()
    if library is None:
        return {"available": False, "error": _load_error or "unavailable"}
    return {"available": True, "path": library.path, "abi_version": library.abi_version}


def _require_library() -> _Library:
    library = _get_library()
    if library is None:
        raise NativeImageUnavailable(_load_error or "cubby_image 动态库不可用")
    return library


def _path_bytes(path: Any) -> bytes:
    text = os.path.abspath(os.fspath(path))
    if not isinstance(text, str):
        raise NativeImageError("path", 7)
    return text.encode("utf-8") + b"\x00"


def _check(code: int, operation: str) -> None:
    if int(code) != OK:
        raise NativeImageError(operation, int(code))


def _consume_buffer(library: _Library, buf: CubbyImageBuffer, operation: str) -> NativeImage:
    try:
        data = ctypes.string_at(buf.data, buf.len) if buf.len else b""
        mime = ctypes.string_at(buf.mime).decode("ascii", "replace") if buf.mime else ""
        return NativeImage(
            data=data, mime=mime, width=int(buf.width), height=int(buf.height),
            frames=int(buf.frames), format=int(buf.format),
        )
    finally:
        library.cdll.cubby_image_buffer_free(ctypes.byref(buf))


def default_limits() -> dict[str, int]:
    library = _require_library()
    value = CubbyImageLimits()
    _check(library.cdll.cubby_image_default_limits(ctypes.byref(value)), "default_limits")
    names = (
        "max_side", "max_animation_frames", "max_decode_pixels", "max_file_bytes",
        "max_thumbnail_output_bytes", "max_strip_output_bytes",
        "max_animation_total_pixels", "max_animation_output_bytes",
        "max_animation_frame_bytes",
    )
    return {name: int(getattr(value, name)) for name in names}


def thumbnail(
    path: Any, max_width: int, max_height: int, quality: int = 85,
    cancel: Optional[ctypes.c_void_p] = None,
    max_decode_pixels: Optional[int] = None,
) -> NativeImage:
    library = _require_library()
    limits: Optional[CubbyImageLimits] = None
    limits_ptr = None
    if max_decode_pixels is not None:
        limits = CubbyImageLimits()
        _check(library.cdll.cubby_image_default_limits(ctypes.byref(limits)), "default_limits")
        limits.max_decode_pixels = int(max_decode_pixels)
        limits_ptr = ctypes.byref(limits)
    buf = CubbyImageBuffer()
    code = library.cdll.cubby_image_thumbnail(
        _path_bytes(path), int(max_width), int(max_height), int(quality),
        limits_ptr, cancel, ctypes.byref(buf),
    )
    _check(code, "thumbnail")
    return _consume_buffer(library, buf, "thumbnail")


def dimensions(path: Any) -> tuple[int, int]:
    library = _require_library()
    width = ctypes.c_uint32()
    height = ctypes.c_uint32()
    code = library.cdll.cubby_image_dimensions(
        _path_bytes(path), ctypes.byref(width), ctypes.byref(height), None,
    )
    _check(code, "dimensions")
    return int(width.value), int(height.value)


def dhash(path: Any, cancel: Optional[ctypes.c_void_p] = None) -> int:
    library = _require_library()
    value = ctypes.c_uint64()
    code = library.cdll.cubby_image_dhash(
        _path_bytes(path), ctypes.byref(value), None, cancel,
    )
    _check(code, "dhash")
    return int(value.value)


def gif_to_webp(path: Any, cancel: Optional[ctypes.c_void_p] = None) -> NativeImage:
    library = _require_library()
    buf = CubbyImageBuffer()
    code = library.cdll.cubby_image_gif_to_webp(
        _path_bytes(path), None, cancel, ctypes.byref(buf),
    )
    _check(code, "gif_to_webp")
    return _consume_buffer(library, buf, "gif_to_webp")


def ugoira_to_webp(
    frame_paths: Sequence[Any], delays_ms: Sequence[int], quality: float = 90.0,
    loop_count: int = 0, cancel: Optional[ctypes.c_void_p] = None,
) -> NativeImage:
    library = _require_library()
    if len(frame_paths) != len(delays_ms) or not frame_paths:
        raise ValueError("帧路径与时长必须非空且等长")
    encoded = [_path_bytes(path) for path in frame_paths]
    pointers = (ctypes.c_char_p * len(encoded))(*encoded)
    delays = (ctypes.c_uint32 * len(delays_ms))(
        *(max(0, min(0xFFFFFFFF, int(value))) for value in delays_ms)
    )
    buf = CubbyImageBuffer()
    code = library.cdll.cubby_image_ugoira_to_webp(
        pointers, len(encoded), delays, ctypes.c_float(float(quality)), int(loop_count),
        None, cancel, ctypes.byref(buf),
    )
    _check(code, "ugoira_to_webp")
    return _consume_buffer(library, buf, "ugoira_to_webp")


def reorder_strips(
    data: bytes, segments: int, quality: int = 75,
    cancel: Optional[ctypes.c_void_p] = None,
) -> NativeImage:
    library = _require_library()
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data 必须是类字节对象")
    raw = bytes(data)
    source = (ctypes.c_uint8 * len(raw)).from_buffer_copy(raw) if raw else None
    buf = CubbyImageBuffer()
    code = library.cdll.cubby_image_reorder_strips(
        ctypes.cast(source, ctypes.POINTER(ctypes.c_uint8)) if source is not None else None,
        len(raw), int(segments), int(quality), None, cancel, ctypes.byref(buf),
    )
    _check(code, "reorder_strips")
    return _consume_buffer(library, buf, "reorder_strips")


class Cancel:
    """取消句柄；保证 close 前所有调用已返回，close 幂等。"""

    def __init__(self) -> None:
        library = _require_library()
        self._library: Optional[_Library] = library
        self._handle = library.cdll.cubby_image_cancel_create()
        if not self._handle:
            self._library = None
            raise NativeImageUnavailable("cubby_image 取消句柄创建失败")

    def trigger(self) -> None:
        if self._handle and self._library is not None:
            self._library.cdll.cubby_image_cancel_trigger(self._handle)

    def close(self) -> None:
        if self._handle and self._library is not None:
            self._library.cdll.cubby_image_cancel_free(self._handle)
            self._handle = None
            self._library = None

    def __enter__(self) -> "Cancel":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def ensure_loadable() -> None:
    """启动时显式检查动态库，失败抛出可诊断错误。"""
    library = _require_library()
    default_limits()
    if library.abi_version != 1:
        raise NativeImageUnavailable(f"ABI {library.abi_version} 不受支持")
