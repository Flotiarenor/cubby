#!/usr/bin/env python3
"""cubby_image 动态库的 Python ctypes 冒烟（主机端，Pillow 仅作 dev oracle）。

用法：
    venv/Scripts/python.exe native/image-ffi/tests/ctypes_smoke.py [--lib <cubby_image_ffi.dll>]

默认在 native/target/release 下查找 `cubby_image_ffi.dll`（Windows）或 `libcubby_image_ffi.so`，
并兼容改名后的 `cubby_image.dll` / `libcubby_image.so`。
覆盖：六类 C ABI 操作、ABI 版本、limits/错误码、取消句柄、输出释放与重复释放、
动画 loop/时长/像素/alpha（GIF 有限/无限循环、单帧 GIF、ugoira 帧）、条带任意格式、
多线程并发。真实设备上的 Android .so 不在本脚本范围内（由交叉编译验收脚本验证）。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import ctypes
import io
import os
import struct
import tempfile
from pathlib import Path

try:
    from PIL import Image
except ImportError as exc:  # pragma: no cover
    raise SystemExit(f"需要 Pillow 作为开发对拍 oracle: {exc}") from exc

OK = 0
ERR_UNSUPPORTED = 1
ERR_INVALID_IMAGE = 2
ERR_TOO_LARGE = 3
ERR_IO = 4
ERR_CANCELLED = 5
ERR_INTERNAL = 6
ERR_INVALID_ARGUMENT = 7

FORMAT_JPEG = 1
FORMAT_PNG = 2
FORMAT_GIF = 3
FORMAT_BMP = 4
FORMAT_WEBP = 5


class Limits(ctypes.Structure):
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


class Buffer(ctypes.Structure):
    _fields_ = [
        ("data", ctypes.POINTER(ctypes.c_uint8)),
        ("len", ctypes.c_size_t),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("frames", ctypes.c_uint32),
        ("format", ctypes.c_uint32),
        ("mime", ctypes.c_char_p),
    ]


def default_library_path() -> Path:
    native = Path(__file__).resolve().parents[2]
    release = native / "target" / "release"
    names = (
        ["cubby_image_ffi.dll", "cubby_image.dll"]
        if os.name == "nt"
        else ["libcubby_image_ffi.so", "libcubby_image.so"]
    )
    for name in names:
        candidate = release / name
        if candidate.is_file():
            return candidate
    return release / names[0]


def load_library(path: Path) -> ctypes.CDLL:
    lib = ctypes.CDLL(str(path))
    lib.cubby_image_abi_version.argtypes = []
    lib.cubby_image_abi_version.restype = ctypes.c_uint32
    lib.cubby_image_default_limits.argtypes = [ctypes.POINTER(Limits)]
    lib.cubby_image_default_limits.restype = ctypes.c_int32
    lib.cubby_image_cancel_create.argtypes = []
    lib.cubby_image_cancel_create.restype = ctypes.c_void_p
    lib.cubby_image_cancel_trigger.argtypes = [ctypes.c_void_p]
    lib.cubby_image_cancel_trigger.restype = None
    lib.cubby_image_cancel_free.argtypes = [ctypes.c_void_p]
    lib.cubby_image_cancel_free.restype = None
    lib.cubby_image_buffer_free.argtypes = [ctypes.POINTER(Buffer)]
    lib.cubby_image_buffer_free.restype = None
    lib.cubby_image_thumbnail.argtypes = [
        ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint8,
        ctypes.POINTER(Limits), ctypes.c_void_p, ctypes.POINTER(Buffer),
    ]
    lib.cubby_image_thumbnail.restype = ctypes.c_int32
    lib.cubby_image_dimensions.argtypes = [
        ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(Limits),
    ]
    lib.cubby_image_dimensions.restype = ctypes.c_int32
    lib.cubby_image_dhash.argtypes = [
        ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(Limits),
        ctypes.c_void_p,
    ]
    lib.cubby_image_dhash.restype = ctypes.c_int32
    lib.cubby_image_gif_to_webp.argtypes = [
        ctypes.c_char_p, ctypes.POINTER(Limits), ctypes.c_void_p, ctypes.POINTER(Buffer),
    ]
    lib.cubby_image_gif_to_webp.restype = ctypes.c_int32
    lib.cubby_image_ugoira_to_webp.argtypes = [
        ctypes.POINTER(ctypes.c_char_p), ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_float, ctypes.c_int32, ctypes.POINTER(Limits), ctypes.c_void_p,
        ctypes.POINTER(Buffer),
    ]
    lib.cubby_image_ugoira_to_webp.restype = ctypes.c_int32
    lib.cubby_image_reorder_strips.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint8,
        ctypes.POINTER(Limits), ctypes.c_void_p, ctypes.POINTER(Buffer),
    ]
    lib.cubby_image_reorder_strips.restype = ctypes.c_int32
    return lib


def cpath(path: Path) -> bytes:
    return str(path).encode("utf-8")


def empty_buffer() -> Buffer:
    return Buffer()


def assert_cleared(buf: Buffer, label: str) -> None:
    assert not buf.data, f"{label}: data must be NULL/cleared"
    assert buf.len == 0, f"{label}: len={buf.len}"
    assert (buf.width, buf.height, buf.frames, buf.format) == (0, 0, 0, 0), (
        f"{label}: dims/format not cleared: {(buf.width, buf.height, buf.frames, buf.format)}"
    )
    assert not buf.mime, f"{label}: mime not cleared"


def take_buffer(lib: ctypes.CDLL, buf: Buffer) -> tuple[bytes, str, dict]:
    assert buf.data and buf.len > 0, "successful output must carry bytes"
    data = ctypes.string_at(buf.data, buf.len)
    mime = buf.mime.decode("ascii") if buf.mime else ""
    meta = {"width": buf.width, "height": buf.height, "frames": buf.frames, "format": buf.format}
    lib.cubby_image_buffer_free(ctypes.byref(buf))
    assert_cleared(buf, "after buffer_free")
    lib.cubby_image_buffer_free(ctypes.byref(buf))  # 重复释放安全
    return data, mime, meta


def riff_chunks(data: bytes) -> dict[bytes, bytes]:
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP", data[:12]
    chunks: dict[bytes, bytes] = {}
    offset = 12
    while offset + 8 <= len(data):
        name = data[offset:offset + 4]
        length = struct.unpack_from("<I", data, offset + 4)[0]
        payload = data[offset + 8:offset + 8 + length]
        chunks.setdefault(name, payload)
        offset += 8 + length + (length & 1)
    return chunks


def pillow_dhash(path: Path) -> int:
    with Image.open(path) as image:
        small = image.convert("L").resize((9, 8))
        raw = small.get_flattened_data() if hasattr(small, "get_flattened_data") else small.getdata()
        pixels = list(raw)  # type: ignore[arg-type]
    value = 0
    for row in range(8):
        for col in range(8):
            value <<= 1
            if pixels[row * 9 + col] > pixels[row * 9 + col + 1]:
                value |= 1
    return value


def webp_frames(data: bytes) -> tuple[list[int], list[list[tuple[int, int, int, int]]]]:
    durations: list[int] = []
    first_pixels: list[tuple[int, int, int, int]] = []
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "WEBP", image.format
        for index in range(getattr(image, "n_frames", 1)):
            image.seek(index)
            image.load()
            durations.append(int(image.info.get("duration") or 0))
            rgba = image.convert("RGBA")
            first_pixels.append(rgba.getpixel((0, 0)))
    return durations, first_pixels


def make_gif(path: Path, colors: list[tuple[int, int, int]], durations: list[int], loop: int | None) -> None:
    frames = [Image.new("RGB", (16, 12), color) for color in colors]
    kwargs: dict = {"save_all": True, "append_images": frames[1:], "duration": durations}
    if loop is not None:
        kwargs["loop"] = loop
    if len(frames) == 1:
        kwargs.pop("save_all")
        kwargs.pop("append_images")
        kwargs["duration"] = durations[0]
    frames[0].save(path, format="GIF", **kwargs)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lib", type=Path, default=None)
    args = parser.parse_args()
    lib_path = args.lib or default_library_path()
    if not lib_path.is_file():
        print(f"FAIL 找不到动态库: {lib_path}（先 cargo build --release -p cubby-image-ffi）")
        return 2
    lib = load_library(lib_path)
    print(f"loaded {lib_path}")

    assert lib.cubby_image_abi_version() == 1
    print("PASS abi_version = 1")

    limits = Limits()
    assert lib.cubby_image_default_limits(ctypes.byref(limits)) == OK
    assert lib.cubby_image_default_limits(None) == ERR_INVALID_ARGUMENT
    assert limits.max_side == 32768 and limits.max_animation_output_bytes == 16 * 1024 * 1024, limits
    print("PASS default_limits (host/desktop)", limits.max_side, limits.max_animation_output_bytes)

    with tempfile.TemporaryDirectory(prefix="cubby-ffi-smoke-") as raw_tmp:
        tmp = Path(raw_tmp)
        # ---- fixtures ----
        png_gradient = Image.new("RGBA", (64, 48))
        for y in range(48):
            for x in range(64):
                png_gradient.putpixel((x, y), (x * 4 % 256, y * 5 % 256, (x + y) * 2 % 256, 255))
        png_path = tmp / "photo.png"
        png_gradient.save(png_path)
        jpeg_path = tmp / "photo.jpg"
        png_gradient.convert("RGB").save(jpeg_path, quality=90)
        text_path = tmp / "notes.txt"
        text_path.write_bytes(b"not an image")
        corrupt_path = tmp / "corrupt.png"
        corrupt_path.write_bytes(b"\x89PNG\r\n\x1a\nthis is truncated")
        fake_png_path = tmp / "fake.png"
        fake_png_path.write_bytes(b"plain text pretending to be a png")
        missing_path = tmp / "missing.png"

        # ---- thumbnail ----
        buf = empty_buffer()
        status = lib.cubby_image_thumbnail(cpath(png_path), 32, 32, 85, None, None, ctypes.byref(buf))
        assert status == OK, status
        data, mime, meta = take_buffer(lib, buf)
        assert mime == "image/png" and meta["format"] == FORMAT_PNG
        assert (meta["width"], meta["height"], meta["frames"]) == (32, 24, 1), meta
        with Image.open(io.BytesIO(data)) as decoded:
            assert decoded.format == "PNG" and decoded.size == (32, 24)
        # 非方形包围盒（与 Pillow 取整一致）+ JPEG 源保持 JPEG。
        buf = empty_buffer()
        assert lib.cubby_image_thumbnail(cpath(jpeg_path), 30, 20, 85, None, None, ctypes.byref(buf)) == OK
        data, mime, meta = take_buffer(lib, buf)
        assert mime == "image/jpeg" and meta["format"] == FORMAT_JPEG and (meta["width"], meta["height"]) == (27, 20), meta
        with Image.open(io.BytesIO(data)) as decoded:
            assert decoded.format == "JPEG" and decoded.size == (27, 20)
        print("PASS thumbnail (PNG/JPEG, box, MIME, ownership)")

        # ---- dimensions ----
        width = ctypes.c_uint32(7)
        height = ctypes.c_uint32(7)
        assert lib.cubby_image_dimensions(cpath(png_path), ctypes.byref(width), ctypes.byref(height), None) == OK
        assert (width.value, height.value) == (64, 48)
        width.value = height.value = 77
        status = lib.cubby_image_dimensions(cpath(png_path), ctypes.byref(width), None, None)
        assert status == ERR_INVALID_ARGUMENT and width.value == 0, (status, width.value)
        width.value = height.value = 77
        status = lib.cubby_image_dimensions(cpath(png_path), None, ctypes.byref(height), None)
        assert status == ERR_INVALID_ARGUMENT and height.value == 0, (status, height.value)
        for bad_path, expected in [
            (text_path, ERR_UNSUPPORTED),
            (corrupt_path, ERR_INVALID_IMAGE),
            (fake_png_path, ERR_INVALID_IMAGE),
            (missing_path, ERR_IO),
        ]:
            width.value = height.value = 99
            status = lib.cubby_image_dimensions(cpath(bad_path), ctypes.byref(width), ctypes.byref(height), None)
            assert status == expected, (bad_path.name, status, expected)
            assert (width.value, height.value) == (0, 0)
        print("PASS dimensions (format validation, zeroed outputs)")

        # ---- dHash ----
        digest = ctypes.c_uint64(0)
        assert lib.cubby_image_dhash(cpath(png_path), ctypes.byref(digest), None, None) == OK
        first = digest.value
        assert lib.cubby_image_dhash(cpath(png_path), ctypes.byref(digest), None, None) == OK
        assert digest.value == first
        oracle = pillow_dhash(png_path)
        distance = (first ^ oracle).bit_count()
        print(f"PASS dhash {first:#018x} vs Pillow {oracle:#018x} hamming={distance}")
        assert distance <= 8, f"unexpected dHash divergence: {distance}"
        digest.value = 0xDEADBEEF
        assert lib.cubby_image_dhash(cpath(missing_path), ctypes.byref(digest), None, None) == ERR_IO
        assert digest.value == 0
        digest.value = 0xDEADBEEF
        assert lib.cubby_image_dhash(cpath(fake_png_path), ctypes.byref(digest), None, None) == ERR_INVALID_IMAGE
        assert digest.value == 0
        print("PASS dhash error clears output")

        # ---- GIF -> lossless animated WebP ----
        colors = [(240, 10, 10), (10, 240, 10), (10, 10, 240)]
        gif_loop3 = tmp / "loop3.gif"
        make_gif(gif_loop3, colors, [80, 120, 50], 3)
        gif_inf = tmp / "infinite.gif"
        make_gif(gif_inf, colors[:2], [100, 100], 0)
        gif_single = tmp / "single.gif"
        make_gif(gif_single, colors[:1], [100], None)

        buf = empty_buffer()
        assert lib.cubby_image_gif_to_webp(cpath(gif_loop3), None, None, ctypes.byref(buf)) == OK
        webp, mime, meta = take_buffer(lib, buf)
        assert mime == "image/webp" and meta["format"] == FORMAT_WEBP
        assert (meta["width"], meta["height"], meta["frames"]) == (16, 12, 3), meta
        chunks = riff_chunks(webp)
        assert b"ANIM" in chunks and struct.unpack_from("<H", chunks[b"ANIM"], 4)[0] == 3
        durations, pixels = webp_frames(webp)
        assert durations == [80, 120, 50], durations
        for got, rgb in zip(pixels, colors, strict=True):
            assert got[3] == 255 and max(abs(got[i] - rgb[i]) for i in range(3)) <= 8, (got, rgb)
        with Image.open(io.BytesIO(webp)) as decoded:
            assert decoded.n_frames == 3 and int(decoded.info.get("loop", -1)) == 3, decoded.info

        buf = empty_buffer()
        assert lib.cubby_image_gif_to_webp(cpath(gif_inf), None, None, ctypes.byref(buf)) == OK
        webp_inf, _, meta_inf = take_buffer(lib, buf)
        assert meta_inf["frames"] == 2
        assert struct.unpack_from("<H", riff_chunks(webp_inf)[b"ANIM"], 4)[0] == 0
        with Image.open(io.BytesIO(webp_inf)) as decoded:
            assert int(decoded.info.get("loop", -1)) == 0

        buf = empty_buffer()
        assert lib.cubby_image_gif_to_webp(cpath(gif_single), None, None, ctypes.byref(buf)) == OK
        webp_single, _, meta_single = take_buffer(lib, buf)
        assert meta_single["frames"] == 1
        single_chunks = riff_chunks(webp_single)
        assert b"VP8L" in single_chunks, f"single-frame GIF must be static lossless WebP: {sorted(single_chunks)}"
        assert not any(name in single_chunks for name in (b"VP8X", b"ANIM", b"ANMF")), (
            f"single-frame GIF must not be an animated container: {sorted(single_chunks)}"
        )
        durations, pixels = webp_frames(webp_single)
        assert len(durations) == 1 and pixels[0][3] == 255
        print("PASS gif_to_webp (multi-frame ANIM/loop 0/3, durations, pixels; single static VP8L without ANIM)")

        # ---- ugoira frames -> lossy opaque animated WebP ----
        frame_colors = [(250, 20, 20, 0), (20, 250, 20, 64), (20, 20, 250, 128)]
        frame_paths: list[Path] = []
        for index, color in enumerate(frame_colors):
            frame_path = tmp / f"frame-{index}.png"
            Image.new("RGBA", (24, 18), color).save(frame_path)
            frame_paths.append(frame_path)
        raw_paths = [cpath(path) for path in frame_paths]
        path_array = (ctypes.c_char_p * len(raw_paths))(*raw_paths)
        delays = (ctypes.c_uint32 * 3)(80, 120, 50)
        buf = empty_buffer()
        status = lib.cubby_image_ugoira_to_webp(
            path_array, 3, delays, ctypes.c_float(100.0), 3, None, None, ctypes.byref(buf))
        assert status == OK, status
        webp, mime, meta = take_buffer(lib, buf)
        assert mime == "image/webp" and meta["format"] == FORMAT_WEBP
        assert (meta["width"], meta["height"], meta["frames"]) == (24, 18, 3), meta
        chunks = riff_chunks(webp)
        assert struct.unpack_from("<H", chunks[b"ANIM"], 4)[0] == 3
        assert b"ALPH" not in chunks, "ugoira output must be opaque (no ALPH chunk)"
        durations, pixels = webp_frames(webp)
        assert durations == [80, 120, 50], durations
        for got, expected in zip(pixels, frame_colors, strict=True):
            assert got[3] == 255, f"alpha must be dropped: {got}"
            for channel in range(3):
                assert abs(got[channel] - expected[channel]) <= 24, (got, expected)
        print("PASS ugoira_to_webp (opaque alpha dropped, loop=3, durations, RGB lossy tolerance)")

        # ---- reorder strips (any supported format) ----
        source = Image.new("RGB", (30, 48))
        for y in range(48):
            for x in range(30):
                source.putpixel((x, y), (x * 8 % 256, y * 5 % 256, (x + y) * 3 % 256))
        strip_inputs = {
            "png": tmp / "strip.png",
            "jpeg": tmp / "strip.jpg",
            "webp": tmp / "strip.webp",
            "bmp": tmp / "strip.bmp",
            "gif": tmp / "strip.gif",
        }
        source.save(strip_inputs["png"], "PNG")
        source.save(strip_inputs["jpeg"], "JPEG", quality=90)
        source.save(strip_inputs["webp"], "WEBP", quality=90)
        source.save(strip_inputs["bmp"], "BMP")
        source.save(strip_inputs["gif"], "GIF")
        for label, path in strip_inputs.items():
            raw = path.read_bytes()
            cdata = ctypes.create_string_buffer(raw, len(raw))
            buf = empty_buffer()
            status = lib.cubby_image_reorder_strips(cdata, len(raw), 4, 80, None, None, ctypes.byref(buf))
            assert status == OK, (label, status)
            jpeg, mime, meta = take_buffer(lib, buf)
            assert mime == "image/jpeg" and meta["format"] == FORMAT_JPEG and meta["frames"] == 1
            assert (meta["width"], meta["height"]) == (30, 48), (label, meta)
            with Image.open(io.BytesIO(jpeg)) as decoded:
                assert decoded.format == "JPEG" and decoded.size == (30, 48)
        tiny = Image.new("RGB", (8, 6))
        for y in range(6):
            for x in range(8):
                tiny.putpixel((x, y), (y * 40, 30, 200))
        tiny_path = tmp / "tiny.png"
        tiny.save(tiny_path, "PNG")
        raw = tiny_path.read_bytes()
        cdata = ctypes.create_string_buffer(raw, len(raw))
        outputs = []
        for segments in (10, 0):
            buf = empty_buffer()
            assert lib.cubby_image_reorder_strips(cdata, len(raw), segments, 80, None, None, ctypes.byref(buf)) == OK
            data, _, _ = take_buffer(lib, buf)
            outputs.append(data)
        assert outputs[0] == outputs[1], "height < segments must equal no reorder"
        print("PASS reorder_strips (PNG/JPEG/WebP/BMP/GIF, height<segments unchanged, ownership)")

        # ---- error codes / limits / cancel ----
        def assert_fail(fn, expected: int, buf: Buffer, label: str) -> None:
            status = fn()
            assert status == expected, f"{label}: status={status}, expected={expected}"
            assert_cleared(buf, label)

        buf = empty_buffer()
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(png_path), 0, 16, 80, None, None, ctypes.byref(buf)),
                    ERR_INVALID_ARGUMENT, buf, "thumbnail zero width")
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(png_path), 16, 16, 101, None, None, ctypes.byref(buf)),
                    ERR_INVALID_ARGUMENT, buf, "thumbnail quality")
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(text_path), 16, 16, 80, None, None, ctypes.byref(buf)),
                    ERR_UNSUPPORTED, buf, "thumbnail txt")
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(corrupt_path), 16, 16, 80, None, None, ctypes.byref(buf)),
                    ERR_INVALID_IMAGE, buf, "thumbnail corrupt")
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(fake_png_path), 16, 16, 80, None, None, ctypes.byref(buf)),
                    ERR_INVALID_IMAGE, buf, "thumbnail garbage with supported extension")
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(missing_path), 16, 16, 80, None, None, ctypes.byref(buf)),
                    ERR_IO, buf, "thumbnail missing")
        assert_fail(lambda: lib.cubby_image_thumbnail(b"relative.png", 16, 16, 80, None, None, ctypes.byref(buf)),
                    ERR_INVALID_ARGUMENT, buf, "thumbnail relative path")
        assert_fail(lambda: lib.cubby_image_thumbnail(b"C:\\bad\xff.png", 16, 16, 80, None, None, ctypes.byref(buf)),
                    ERR_INVALID_ARGUMENT, buf, "thumbnail non-utf8")
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(png_path), 16, 16, 80, None, None, None),
                    ERR_INVALID_ARGUMENT, buf, "thumbnail null out")

        tight = Limits()
        assert lib.cubby_image_default_limits(ctypes.byref(tight)) == OK
        tight.max_thumbnail_output_bytes = 16
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(png_path), 16, 16, 80, ctypes.byref(tight), None, ctypes.byref(buf)),
                    ERR_TOO_LARGE, buf, "thumbnail output limit")
        tight = Limits()
        assert lib.cubby_image_default_limits(ctypes.byref(tight)) == OK
        tight.max_animation_output_bytes = 16
        assert_fail(lambda: lib.cubby_image_gif_to_webp(cpath(gif_loop3), ctypes.byref(tight), None, ctypes.byref(buf)),
                    ERR_TOO_LARGE, buf, "gif animation output limit")
        tight = Limits()
        assert lib.cubby_image_default_limits(ctypes.byref(tight)) == OK
        tight.max_animation_frames = 2
        assert_fail(lambda: lib.cubby_image_ugoira_to_webp(path_array, 3, delays, 90.0, 0, ctypes.byref(tight), None, ctypes.byref(buf)),
                    ERR_TOO_LARGE, buf, "ugoira frame limit")
        tight = Limits()
        assert lib.cubby_image_default_limits(ctypes.byref(tight)) == OK
        tight.max_strip_output_bytes = 16
        raw = strip_inputs["png"].read_bytes()
        cdata = ctypes.create_string_buffer(raw, len(raw))
        assert_fail(lambda: lib.cubby_image_reorder_strips(cdata, len(raw), 4, 80, ctypes.byref(tight), None, ctypes.byref(buf)),
                    ERR_TOO_LARGE, buf, "strip output limit")
        zero = Limits()
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(png_path), 16, 16, 80, ctypes.byref(zero), None, ctypes.byref(buf)),
                    ERR_INVALID_ARGUMENT, buf, "all-zero limits")
        garbage = b"this is not an image"
        gdata = ctypes.create_string_buffer(garbage, len(garbage))
        assert_fail(lambda: lib.cubby_image_reorder_strips(gdata, len(garbage), 4, 80, None, None, ctypes.byref(buf)),
                    ERR_UNSUPPORTED, buf, "strip garbage")
        truncated = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR\x00\x00"
        tdata = ctypes.create_string_buffer(truncated, len(truncated))
        assert_fail(lambda: lib.cubby_image_reorder_strips(tdata, len(truncated), 4, 80, None, None, ctypes.byref(buf)),
                    ERR_INVALID_IMAGE, buf, "strip truncated")
        assert_fail(lambda: lib.cubby_image_reorder_strips(cdata, len(raw), 257, 80, None, None, ctypes.byref(buf)),
                    ERR_INVALID_ARGUMENT, buf, "strip segments")
        assert_fail(lambda: lib.cubby_image_ugoira_to_webp(path_array, 3, delays, float("nan"), 0, None, None, ctypes.byref(buf)),
                    ERR_INVALID_ARGUMENT, buf, "ugoira NaN quality")
        assert_fail(lambda: lib.cubby_image_ugoira_to_webp(path_array, 3, delays, 90.0, -1, None, None, ctypes.byref(buf)),
                    ERR_INVALID_ARGUMENT, buf, "ugoira negative loop")
        print("PASS error codes / limits / cleared outputs")

        cancel = lib.cubby_image_cancel_create()
        assert cancel
        lib.cubby_image_cancel_trigger(cancel)
        assert_fail(lambda: lib.cubby_image_thumbnail(cpath(png_path), 16, 16, 80, None, cancel, ctypes.byref(buf)),
                    ERR_CANCELLED, buf, "thumbnail cancelled")
        assert_fail(lambda: lib.cubby_image_gif_to_webp(cpath(gif_loop3), None, cancel, ctypes.byref(buf)),
                    ERR_CANCELLED, buf, "gif cancelled")
        assert_fail(lambda: lib.cubby_image_ugoira_to_webp(path_array, 3, delays, 90.0, 0, None, cancel, ctypes.byref(buf)),
                    ERR_CANCELLED, buf, "ugoira cancelled")
        assert_fail(lambda: lib.cubby_image_reorder_strips(cdata, len(raw), 4, 80, None, cancel, ctypes.byref(buf)),
                    ERR_CANCELLED, buf, "strip cancelled")
        digest = ctypes.c_uint64(123)
        assert lib.cubby_image_dhash(cpath(png_path), ctypes.byref(digest), None, cancel) == ERR_CANCELLED
        assert digest.value == 0
        lib.cubby_image_cancel_free(cancel)
        lib.cubby_image_cancel_free(None)
        print("PASS cancel handle (pre-triggered, all long operations)")

        # ---- multithreaded concurrency ----
        expected_hash = first

        def worker(index: int) -> int:
            c_png = cpath(png_path)
            c_gif = cpath(gif_loop3)
            for round_no in range(4):
                box = 16 + ((index * 3 + round_no) % 20)
                local = empty_buffer()
                status = lib.cubby_image_thumbnail(c_png, box, box, 85, None, None, ctypes.byref(local))
                assert status == OK
                data, mime, meta = take_buffer(lib, local)
                assert mime == "image/png" and meta["width"] <= box and meta["height"] <= box
                with Image.open(io.BytesIO(data)) as im:
                    assert im.size == (meta["width"], meta["height"])
                local_digest = ctypes.c_uint64(0)
                assert lib.cubby_image_dhash(c_png, ctypes.byref(local_digest), None, None) == OK
                assert local_digest.value == expected_hash
                local = empty_buffer()
                assert lib.cubby_image_gif_to_webp(c_gif, None, None, ctypes.byref(local)) == OK
                _, _, meta = take_buffer(lib, local)
                assert meta["frames"] == 3
                local = empty_buffer()
                assert lib.cubby_image_reorder_strips(cdata, len(raw), 4, 80, None, None, ctypes.byref(local)) == OK
                _, mime, meta = take_buffer(lib, local)
                assert mime == "image/jpeg" and (meta["width"], meta["height"]) == (30, 48)
            return index

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(worker, range(8)))
        assert results == list(range(8))
        print("PASS multithreaded ctypes calls (8 threads x 4 rounds, GIL released)")

    print("ALL CTYPES SMOKE CHECKS PASSED")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as exc:
        print(f"FAIL {exc}")
        raise
