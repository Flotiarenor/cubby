"""进程内 Rust 图像库（``cubby-image-ffi``，ABI v1）的 Python ctypes 适配层。

Android 由 Chaquopy 进程内加载 APK 的 ``libcubby_image.so``；桌面开发/安装包加载随包
分发的 ``cubby_image_ffi.dll`` / ``libcubby_image_ffi.so``（``native/bin/<platform-key>/``
经 ``tools/build_native.py`` 复制，打包由 ``docs/Releases/spec_common.py`` 收集）。
本模块只封装 C ABI 的结构、所有权、错误码与输入编码，不理解插件业务，也不导入 Pillow。

库定位（按优先级）：
- ``CUBBY_IMAGE_LIBRARY``（兼容既有 Android 引导器）或 ``CUBBY_IMAGE_LIB``：
  - 值为 ``off``（忽略大小写）表示显式禁用进程内图像库；
  - 否则必须是**完整库文件路径**（绝对路径）；指定后不再回退其他候选，路径无效时优雅
    不可用并在 ``status()["error"]`` 给出原因。
- 未设置环境变量时依次尝试：``ANDROID_NATIVE_LIBRARY_DIR`` / ``NATIVE_LIBRARY_DIR`` 目录、
  冻结目录（``sys._MEIPASS``）、可执行文件目录下的 ``native/bin/<platform-key>/``、
  仓库开发目录 ``native/bin/<platform-key>/`` 与 ``native/target/release/``，最后尝试
  平台库名让动态加载器搜索。Android 不从桌面路径猜测，由应用把 native library 目录或
  完整库路径经环境变量传入。

内存与取消契约（与 ``native/image-ffi/include/cubby_image.h`` 一致）：
- 输出缓冲在 Python 侧复制为 ``bytes`` 后，在 ``finally`` 中调用
  ``cubby_image_buffer_free``；失败路径也调用释放（对全零结构安全）。
- ``Cancel`` 的 ``close()`` 幂等，但必须等所有使用该句柄的调用返回之后再调用；适配层
  从不在调用返回前释放调用方传入的取消句柄，也不在内部创建后提前释放。``trigger()``
  可从其他线程调用，但不得与 ``close()`` 并发。
- 适配层只缓存已加载的动态库句柄，不保存解码器/编码器/输出缓冲；``ctypes.CDLL`` 调用
  释放 GIL，可并发执行。
"""

from __future__ import annotations

import ctypes
import math
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Union

OK = 0
ABI_VERSION = 1
CUBBY_IMAGE_MAX_PATH_BYTES = 32768
#: 相册缩略图路径的移动端最低解码像素预算（覆盖约 10344×4760 的高分辨率插画）。
#: ``thumbnail(max_decode_pixels=...)`` 与平台默认预算取较大者：桌面保持 100M 不放宽，
#: Android 从移动端默认 40M 提升到 64M；其它操作继续使用库默认预算。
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
    """C ABI 返回非零错误码。``code`` 为整数，``status`` 为稳定符号名。"""

    def __init__(self, operation: str, code: int) -> None:
        self.operation = operation
        self.code = int(code)
        self.status = ERR_NAMES.get(self.code, f"unknown_{self.code}")
        super().__init__(f"native image {operation} failed: {self.status} ({self.code})")


class NativeImageUnavailable(RuntimeError):
    """动态库缺失、被 ``off`` 禁用、加载失败或 ABI 版本不匹配。"""


@dataclass(frozen=True)
class NativeImage:
    data: bytes
    mime: str
    width: int
    height: int
    frames: int
    format: int

    @property
    def status(self) -> str:
        return "ok"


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
    """opaque 取消句柄占位类型；C ABI 只传指针。"""


def _status_name(code: int) -> str:
    return ERR_NAMES.get(int(code), f"unknown_{int(code)}")


def _is_android() -> bool:
    return (
        sys.platform == "android"
        or "ANDROID_ARGUMENT" in os.environ
        or hasattr(sys, "getandroidapilevel")
    )


def _library_names() -> list[str]:
    if _is_android():
        return ["libcubby_image.so", "libcubby_image_ffi.so"]
    if sys.platform == "win32":
        return ["cubby_image_ffi.dll", "cubby_image.dll"]
    if sys.platform == "darwin":
        return ["libcubby_image_ffi.dylib", "libcubby_image.dylib"]
    return ["libcubby_image_ffi.so", "libcubby_image.so"]


def _configured_library() -> tuple[Optional[str], Optional[str]]:
    """返回 (覆盖值, 使用的环境变量名)；两者都未设置/为空时返回 (None, None)。"""
    for name in ("CUBBY_IMAGE_LIBRARY", "CUBBY_IMAGE_LIB"):
        value = os.environ.get(name)
        if value is not None and value.strip():
            return value.strip(), name
    return None, None


def _platform_relative_names() -> list[str]:
    """当前平台在 ``native/bin/<platform-key>/`` 下的库文件名候选。"""
    try:
        from shell.backend import native_platform
        key = native_platform.platform_key()
    except Exception:
        return []
    names = _library_names()
    return [f"native/bin/{key}/{name}" for name in names]


def _default_library_candidates() -> list[str]:
    """返回默认候选（环境变量覆盖时不走这里，由 ``_get_library`` 单独处理）。"""
    names = _library_names()
    candidates: list[str] = []

    def add_path(path: Path) -> None:
        text = str(path)
        if text not in candidates and path.is_file():
            candidates.append(text)

    def add_dir(directory: Path) -> None:
        for name in names:
            add_path(directory / name)

    for env_name in ("ANDROID_NATIVE_LIBRARY_DIR", "NATIVE_LIBRARY_DIR"):
        configured_dir = os.environ.get(env_name, "").strip()
        if configured_dir and os.path.isabs(configured_dir):
            add_dir(Path(configured_dir))

    rel_paths = _platform_relative_names()
    roots: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if isinstance(meipass, str) and meipass:
            roots.append(Path(meipass))
        roots.append(Path(sys.executable).resolve().parent)
    else:
        # 开发检出：shell/backend/image_native.py → 仓库根
        repo_root = Path(__file__).resolve().parents[2]
        roots.append(repo_root)
        roots.append(Path(sys.executable).resolve().parent)
    for root in roots:
        for rel in rel_paths:
            add_path(root / rel)
        add_dir(root)

    if not getattr(sys, "frozen", False):
        target_release = Path(__file__).resolve().parents[2] / "native" / "target" / "release"
        add_dir(target_release)
    # 最后交给动态加载器按库名搜索（Android dlopen / Linux LD_LIBRARY_PATH / PATH）。
    for name in names:
        if name not in candidates:
            candidates.append(name)
    return candidates


class _Library:
    def __init__(self, path: str) -> None:
        self.path = path
        self.cdll = ctypes.CDLL(path)
        self._bind()
        version = int(self.cdll.cubby_image_abi_version())
        if version != ABI_VERSION:
            raise NativeImageUnavailable(f"不支持的 cubby_image ABI {version}: {path}")
        self.abi_version = version

    def _bind(self) -> None:
        c = self.cdll
        c.cubby_image_abi_version.argtypes = []
        c.cubby_image_abi_version.restype = ctypes.c_uint32
        c.cubby_image_default_limits.argtypes = [ctypes.POINTER(CubbyImageLimits)]
        c.cubby_image_default_limits.restype = ctypes.c_int32
        c.cubby_image_cancel_create.argtypes = []
        c.cubby_image_cancel_create.restype = ctypes.c_void_p
        c.cubby_image_cancel_trigger.argtypes = [ctypes.c_void_p]
        c.cubby_image_cancel_trigger.restype = None
        c.cubby_image_cancel_free.argtypes = [ctypes.c_void_p]
        c.cubby_image_cancel_free.restype = None
        c.cubby_image_buffer_free.argtypes = [ctypes.POINTER(CubbyImageBuffer)]
        c.cubby_image_buffer_free.restype = None

        c.cubby_image_thumbnail.argtypes = [
            ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint8,
            ctypes.POINTER(CubbyImageLimits), ctypes.c_void_p,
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
            ctypes.POINTER(CubbyImageLimits), ctypes.c_void_p,
        ]
        c.cubby_image_dhash.restype = ctypes.c_int32
        c.cubby_image_gif_to_webp.argtypes = [
            ctypes.c_char_p, ctypes.POINTER(CubbyImageLimits),
            ctypes.c_void_p, ctypes.POINTER(CubbyImageBuffer),
        ]
        c.cubby_image_gif_to_webp.restype = ctypes.c_int32
        c.cubby_image_ugoira_to_webp.argtypes = [
            ctypes.POINTER(ctypes.c_char_p), ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_float, ctypes.c_int32,
            ctypes.POINTER(CubbyImageLimits), ctypes.c_void_p,
            ctypes.POINTER(CubbyImageBuffer),
        ]
        c.cubby_image_ugoira_to_webp.restype = ctypes.c_int32
        c.cubby_image_reorder_strips.argtypes = [
            ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t, ctypes.c_uint32,
            ctypes.c_uint8, ctypes.POINTER(CubbyImageLimits),
            ctypes.c_void_p, ctypes.POINTER(CubbyImageBuffer),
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
        configured, configured_name = _configured_library()
        if configured is not None and configured.lower() == "off":
            _library = None
            _load_error = "disabled"
            _loaded = True
            return None
        if configured is not None:
            if not os.path.isabs(configured):
                _library = None
                _load_error = f"{configured_name} 必须是完整库文件路径: {configured!r}"
                _loaded = True
                return None
            candidates = [configured]
        else:
            candidates = _default_library_candidates()
        for candidate in candidates:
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
    """测试/诊断用：清空缓存后重新读取环境变量或指定路径；不释放进程已加载的旧库。"""
    global _library, _load_error, _loaded
    with _lock:
        if library_path:
            os.environ["CUBBY_IMAGE_LIBRARY"] = library_path
        _loaded = False
        _library = None
        _load_error = None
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
    """把路径规范化为绝对 UTF-8 + NUL；非 str 路径、非 UTF-8 或过长按 invalid_argument 拒绝。"""
    try:
        raw = os.fspath(path)
    except TypeError as exc:
        raise NativeImageError("path", 7) from exc
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise NativeImageError("path", 7)
    absolute = os.path.abspath(raw)
    try:
        encoded = absolute.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise NativeImageError("path", 7) from exc
    if len(encoded) > CUBBY_IMAGE_MAX_PATH_BYTES:
        raise NativeImageError("path", 7)
    return encoded + b"\x00"


def _check(code: int, operation: str) -> None:
    if int(code) != OK:
        raise NativeImageError(operation, int(code))


def _checked_int(value: Any, low: int, high: int, operation: str) -> int:
    """在传给 ctypes 前显式校验整数范围，防止静默截断或回绕。"""
    if isinstance(value, bool):
        raise NativeImageError(operation, 7)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise NativeImageError(operation, 7) from exc
    if number < low or number > high:
        raise NativeImageError(operation, 7)
    return number


class Cancel:
    """取消句柄：``trigger`` 与 ``close`` 由内部锁保护，``close`` 幂等且可安全兜底释放。

    调用方仍应等所有使用该句柄的适配层调用返回后再 ``close``，且不得在 ``close`` 后复用该对象。
    适配层各函数绝不提前释放传入的句柄，而是把调用同步返回后才交还控制权。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._library: Optional[_Library] = None
        self._handle: Optional[int] = None
        library = _require_library()
        handle = library.cdll.cubby_image_cancel_create()
        if not handle:
            raise NativeImageUnavailable("cubby_image 取消句柄创建失败")
        self._library = library
        self._handle = handle

    def trigger(self) -> None:
        with self._lock:
            if self._handle and self._library is not None:
                self._library.cdll.cubby_image_cancel_trigger(self._handle)

    def close(self) -> None:
        lock = getattr(self, "_lock", None)
        if lock is None:
            return
        with lock:
            handle = self._handle
            library = self._library
            self._handle = None
            self._library = None
        if handle and library is not None:
            library.cdll.cubby_image_cancel_free(handle)

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._handle is None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def __enter__(self) -> "Cancel":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


CancelLike = Optional[Union[Cancel, ctypes.c_void_p]]


def _cancel_arg(cancel: CancelLike, library: _Library) -> Any:
    if cancel is None:
        return None
    if isinstance(cancel, Cancel):
        with cancel._lock:
            if cancel._library is not library or not cancel._handle:
                raise NativeImageError("cancel", 7)
            return cancel._handle
    if isinstance(cancel, ctypes.c_void_p):
        return cancel
    raise TypeError("cancel 必须是 image_native.Cancel、ctypes.c_void_p 或 None")


def _consume_buffer(library: _Library, buf: CubbyImageBuffer, operation: str) -> NativeImage:
    try:
        if buf.len and not buf.data:
            raise NativeImageError(operation, 6)
        data = ctypes.string_at(buf.data, buf.len) if buf.len else b""
        mime = ctypes.string_at(buf.mime).decode("ascii", "replace") if buf.mime else ""
        return NativeImage(
            data=data, mime=mime, width=int(buf.width), height=int(buf.height),
            frames=int(buf.frames), format=int(buf.format),
        )
    finally:
        library.cdll.cubby_image_buffer_free(ctypes.byref(buf))


def _call_buffer(
    library: _Library, operation: str,
    invoke: Callable[[Any], int],
) -> NativeImage:
    buf = CubbyImageBuffer()
    try:
        code = int(invoke(ctypes.byref(buf)))
    except BaseException:
        library.cdll.cubby_image_buffer_free(ctypes.byref(buf))
        raise
    if code != OK:
        # 失败时 C ABI 已清零输出；仍调用释放（对全零结构安全）兜底并保持所有权闭环。
        library.cdll.cubby_image_buffer_free(ctypes.byref(buf))
        raise NativeImageError(operation, code)
    return _consume_buffer(library, buf, operation)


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
    cancel: CancelLike = None,
    max_decode_pixels: Optional[int] = None,
) -> NativeImage:
    library = _require_library()
    mw = _checked_int(max_width, 1, 4096, "thumbnail")
    mh = _checked_int(max_height, 1, 4096, "thumbnail")
    q = _checked_int(quality, 1, 100, "thumbnail")
    limits: Optional[CubbyImageLimits] = None
    limits_ptr: Any = None
    if max_decode_pixels is not None:
        requested_pixels = _checked_int(max_decode_pixels, 1, 0xFFFFFFFFFFFFFFFF, "thumbnail")
        limits = CubbyImageLimits()
        _check(library.cdll.cubby_image_default_limits(ctypes.byref(limits)), "default_limits")
        # 只作为下限放宽：桌面默认 100M 不被降到 64M，Android 默认 40M 提升到至少 64M。
        limits.max_decode_pixels = max(int(limits.max_decode_pixels), requested_pixels)
        limits_ptr = ctypes.byref(limits)
    return _call_buffer(
        library, "thumbnail",
        lambda out: library.cdll.cubby_image_thumbnail(
            _path_bytes(path), mw, mh, q,
            limits_ptr, _cancel_arg(cancel, library), out,
        ),
    )


def dimensions(path: Any) -> tuple[int, int]:
    library = _require_library()
    width = ctypes.c_uint32()
    height = ctypes.c_uint32()
    code = library.cdll.cubby_image_dimensions(
        _path_bytes(path), ctypes.byref(width), ctypes.byref(height), None,
    )
    _check(code, "dimensions")
    return int(width.value), int(height.value)


def dhash(path: Any, cancel: CancelLike = None) -> int:
    library = _require_library()
    value = ctypes.c_uint64()
    code = library.cdll.cubby_image_dhash(
        _path_bytes(path), ctypes.byref(value), None, _cancel_arg(cancel, library),
    )
    _check(code, "dhash")
    return int(value.value)


def gif_to_webp(path: Any, cancel: CancelLike = None) -> NativeImage:
    library = _require_library()
    return _call_buffer(
        library, "gif_to_webp",
        lambda out: library.cdll.cubby_image_gif_to_webp(
            _path_bytes(path), None, _cancel_arg(cancel, library), out,
        ),
    )


def ugoira_to_webp(
    frame_paths: Sequence[Any], delays_ms: Sequence[int], quality: float = 90.0,
    loop_count: int = 0, cancel: CancelLike = None,
) -> NativeImage:
    library = _require_library()
    if len(frame_paths) != len(delays_ms) or not frame_paths:
        raise ValueError("帧路径与时长必须非空且等长")
    if isinstance(quality, bool):
        raise NativeImageError("ugoira_to_webp", 7)
    try:
        q = float(quality)
    except (TypeError, ValueError) as exc:
        raise NativeImageError("ugoira_to_webp", 7) from exc
    if not math.isfinite(q) or q < 0.0 or q > 100.0:
        raise NativeImageError("ugoira_to_webp", 7)
    lc = _checked_int(loop_count, 0, 65535, "ugoira_to_webp")
    encoded = [_path_bytes(path) for path in frame_paths]
    pointers = (ctypes.c_char_p * len(encoded))(*encoded)
    delays = (ctypes.c_uint32 * len(delays_ms))(
        *(max(0, min(0xFFFFFFFF, int(value))) for value in delays_ms)
    )
    cancel_arg = _cancel_arg(cancel, library)
    return _call_buffer(
        library, "ugoira_to_webp",
        lambda out: library.cdll.cubby_image_ugoira_to_webp(
            pointers, len(encoded), delays, q, lc,
            None, cancel_arg, out,
        ),
    )


def reorder_strips(
    data: bytes, segments: int, quality: int = 75,
    cancel: CancelLike = None,
) -> NativeImage:
    library = _require_library()
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data 必须是类字节对象")
    seg = _checked_int(segments, 0, 256, "reorder_strips")
    q = _checked_int(quality, 1, 100, "reorder_strips")
    raw = bytes(data)
    source = (ctypes.c_uint8 * len(raw)).from_buffer_copy(raw) if raw else None
    cancel_arg = _cancel_arg(cancel, library)
    return _call_buffer(
        library, "reorder_strips",
        lambda out: library.cdll.cubby_image_reorder_strips(
            ctypes.cast(source, ctypes.POINTER(ctypes.c_uint8)) if source is not None else None,
            len(raw), seg, q, None, cancel_arg, out,
        ),
    )


def ensure_loadable() -> None:
    """启动/诊断时显式检查动态库，失败抛出可诊断错误。"""
    library = _require_library()
    default_limits()
    if library.abi_version != ABI_VERSION:
        raise NativeImageUnavailable(f"ABI {library.abi_version} 不受支持")
