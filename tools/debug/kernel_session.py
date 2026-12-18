"""用真实的内核二进制跑协议会话与样本断言（构建 / 验收工具，不是手工调试脚本）。

为什么需要它
------------
原生内核是 sidecar：编译器能证明它构建得过，证明不了它在管道上按协议说话。
`tests/test_native_kernel.py` 用假内核验证 Python 客户端；本脚本用**真实二进制**
从命令行起进程，按 `hello → capabilities → 按能力表逐扩展名 parse_audio / probe_video →
extract_cover → extract_frame → 并发 → cancel → shutdown` 的顺序走一遍，并对结果字段做断言。S5/S6 的 kernel-e2e、打包流水线与产物冒烟也调用它。

样本
----
- `--samples DIR`：目录不存在或缺少同名样本时自动生成合成样本；**已有同名文件直接使用**。
  覆盖 S2a 的五种（`sample.wav`、`sample.mp3`、`sample.flac`、`sample.m4a`、`sample.mp4`）
  与 S2b 新增的 12 种（`sample.aac`、`sample.ogg`、`sample.opus`、`sample.wma`、
  `sample.ape`、`sample.wv`、`sample.mkv`、`sample.webm`、`sample.avi`、`sample.mov`、
  `sample.flv`、`sample.wmv`），共 17 种；合成样本是自写的最小容器字节，不依赖 ffmpeg。
- **合成样本不是真实媒体**：合成 `sample.mp4` 只有容器壳，没有可解码的 H.264 视频流；
  Windows 上平台解码器可用时 `extract_frame` 会返回 `frame_unavailable`，因此真实抽帧
  验收必须先用 ffmpeg 生成真实 H.264 `sample.mp4`（其余 16 个可直接用合成样本补齐），
  再用 `--no-generate --expect-frame` 断言。`--no-generate` 不生成样本，目录里必须已有
  全部 17 个同名文件（已有文件即视为"真实/外部样本"，只校验字段形状、格式与容器；
  生成时写入的合成样本才按内置期望值比对）。
- `--no-generate`：不生成任何样本；目录里必须已有全部 17 个同名文件。真实解码样本由
  S5/S6 用 ffmpeg 生成同名文件后以 `--no-generate` 调用（ffmpeg 生成不了的格式可先不带
  `--no-generate` 跑一次补齐合成样本）。
- 未传 `--samples`：在系统临时目录建一个带 `cubby-kernel-samples-` 前缀的新目录并生成
  17 种样本。
- 扩展名对应的样本文件名是 `sample<ext>`（如 `.mkv` → `sample.mkv`）；会话遍历
  `capabilities.parsers.audio` / `video` 的每一项，要求目录里存在它的样本并校验返回
  字段；`parsers.embedded_cover` 的每一项跑 `extract_cover`。

断言开关
--------
- `--expect-no-decoder`：断言 `extract_frame` 返回 `decoder_unavailable`，且 capabilities 的 `decoders.video_frame` 为空数组。**只适用于没有可用解码器的平台**（非 Windows；S6 之前的 Linux）或空注册表测试；Windows 上平台解码器已实装，该断言不再成立，改用真实 H.264 样本 + `--expect-frame --no-generate`。
- `--expect-frame`：断言 `extract_frame` 抽帧成功（JPEG 头、宽度不超过 `max_width`、`mime` 为 `image/jpeg`、`seek` 在请求列表里、`decoder` 非空），且 `decoders.video_frame` 非空；需要真实可解码的 `sample.mp4`。
- 两个都不给：打印 `extract_frame` 的结果状态，不断言。

`--app-url`
-----------
只传 `--app-url` 时可省略 `--bin`：不做协议会话，只做应用侧探针。只轮询壳的 `/health`，
就绪后 `POST /api/media-player__media_kernel_status`（请求头 `X-Cubby-Token`，体
`{"kwargs": {"probe": true}}`），读取 `result.state` 并断言为 `ready`，同时断言
`result.capabilities.parsers.audio` 非空；再加 `--app-expect-no-video-decoder` 时另断言
`result.capabilities.decoders.video_frame == []`（Linux `debian:12` 容器用）。不负责启动壳。
令牌缺省读 `<CUBBY_HOME>/.config/auth_token.txt`（未设 `CUBBY_HOME` 时按开发模式读仓库根
`.config/auth_token.txt`）；可用 `--token-file` 覆盖。

退出码：0 全部通过；1 会话/断言失败；2 参数或环境问题（二进制/样本目录/令牌缺失）。

用法：
    # Windows：真实 H.264 样本 + --expect-frame --no-generate（合成样本只用于解析字段）
    venv/Scripts/python.exe tools/debug/kernel_session.py --bin native/bin/windows-x86_64/cubby-kernel.exe --samples <样本目录> --no-generate --expect-frame
    # 没有可用解码器的平台：合成样本 + --expect-no-decoder
    venv/Scripts/python.exe tools/debug/kernel_session.py --bin native/bin/windows-x86_64/cubby-kernel.exe --samples <新目录> --expect-no-decoder
    # 应用侧探针：壳已启动，只需 --app-url（Linux debian:12 容器另加 --app-expect-no-video-decoder）
    venv/Scripts/python.exe tools/debug/kernel_session.py --app-url http://127.0.0.1:18090 --token-file <令牌文件>
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import math
import os
import queue
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from collections import deque
from pathlib import Path
from typing import Any, Sequence

for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, 'reconfigure', None)
    if callable(_reconfigure):
        _reconfigure(encoding='utf-8', errors='replace')

PROJECT_ROOT = Path(__file__).resolve().parents[2]

PROTOCOL_MAJOR = 1
SUPPORTED_PLATFORMS = frozenset({'windows-x86_64', 'linux-x86_64', 'unsupported'})
REQUIRED_METHODS = (
    'capabilities',
    'parse_audio',
    'probe_video',
    'extract_cover',
    'extract_frame',
    'cancel',
    'shutdown',
)
FEATURES_REQUIRED = ('base64_payload_v1', 'cancel_v1')

AUDIO_TAG_FIELDS = ('title', 'artist', 'album', 'album_artist', 'track', 'duration', 'has_cover')
VIDEO_INFO_FIELDS = ('duration', 'width', 'height', 'container', 'video_codec', 'has_embedded_cover')
AUDIO_RESULT_FIELDS = ('format', *AUDIO_TAG_FIELDS)
VIDEO_RESULT_FIELDS = ('format', *VIDEO_INFO_FIELDS)

SAMPLE_NAMES = (
    'sample.wav',
    'sample.mp3',
    'sample.flac',
    'sample.m4a',
    'sample.aac',
    'sample.ogg',
    'sample.opus',
    'sample.wma',
    'sample.ape',
    'sample.wv',
    'sample.mp4',
    'sample.mkv',
    'sample.webm',
    'sample.avi',
    'sample.mov',
    'sample.flv',
    'sample.wmv',
)
AUDIO_SAMPLE_FORMATS = {
    'sample.wav': 'wav',
    'sample.mp3': 'mp3',
    'sample.flac': 'flac',
    'sample.m4a': 'm4a',
    'sample.aac': 'aac',
    'sample.ogg': 'ogg',
    'sample.opus': 'opus',
    'sample.wma': 'wma',
    'sample.ape': 'ape',
    'sample.wv': 'wv',
}
VIDEO_SAMPLE_FORMATS = {
    'sample.mp4': 'mp4',
    'sample.mkv': 'mkv',
    'sample.webm': 'webm',
    'sample.avi': 'avi',
    'sample.mov': 'mov',
    'sample.flv': 'flv',
    'sample.wmv': 'wmv',
}
VIDEO_SAMPLE_CONTAINERS = {
    'sample.mp4': 'isobmff',
    'sample.mkv': 'ebml',
    'sample.webm': 'ebml',
    'sample.avi': 'riff',
    'sample.mov': 'isobmff',
    'sample.flv': 'flv',
    'sample.wmv': 'asf',
}
AUDIO_EXTS_REQUIRED = (
    '.wav',
    '.mp3',
    '.flac',
    '.m4a',
    '.aac',
    '.ogg',
    '.opus',
    '.wma',
    '.ape',
    '.wv',
)
VIDEO_EXTS_REQUIRED = ('.mp4', '.mkv', '.webm', '.avi', '.mov', '.flv', '.wmv')
EMBEDDED_COVER_EXTS = ('.mp3', '.flac', '.m4a', '.mp4', '.aac')

#: 对生成样本的精确期望（只对本次生成的样本断言；复用的已有样本只查字段形状）。
GENERATED_AUDIO_EXPECTATIONS: dict[str, dict[str, Any]] = {
    'sample.wav': {
        'title': 'Cubby Sample WAV',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': None,
        'track': 7,
        'duration': 0.5,
        'has_cover': False,
    },
    'sample.mp3': {
        'title': 'Cubby Sample MP3',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': 'Cubby',
        'track': 3,
        'duration': 10 * 417 * 8 / 128_000,
        'has_cover': True,
    },
    'sample.flac': {
        'title': 'Cubby Sample FLAC',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': 'Cubby',
        'track': 12,
        'duration': 2.0,
        'has_cover': True,
    },
    'sample.m4a': {
        'title': 'Cubby Sample M4A',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': 'Cubby',
        'track': 5,
        'duration': 3.0,
        'has_cover': True,
    },
    'sample.aac': {
        'title': 'Cubby Sample AAC',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': 'Cubby',
        'track': 8,
        'duration': 10 * 1024 / 44_100,
        'has_cover': True,
    },
    'sample.ogg': {
        'title': 'Cubby Sample OGG',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': 'Cubby',
        'track': 6,
        'duration': 2.0,
        'has_cover': False,
    },
    'sample.opus': {
        'title': 'Cubby Sample OPUS',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': 'Cubby',
        'track': 9,
        'duration': 2.0,
        'has_cover': False,
    },
    'sample.wma': {
        'title': 'Cubby Sample WMA',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': 'Cubby',
        'track': 11,
        'duration': 3.0,
        'has_cover': False,
    },
    'sample.ape': {
        'title': 'Cubby Sample APE',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': 'Cubby',
        'track': 8,
        'duration': (2 * 73_728 + 16_384) / 44_100,
        'has_cover': False,
    },
    'sample.wv': {
        'title': 'Cubby Sample WV',
        'artist': 'Cubby',
        'album': 'Cubby Album',
        'album_artist': 'Cubby',
        'track': 10,
        'duration': 2.0,
        'has_cover': False,
    },
}
GENERATED_VIDEO_EXPECTATIONS: dict[str, dict[str, Any]] = {
    'sample.mp4': {
        'format': 'mp4',
        'duration': 5.0,
        'width': 1280,
        'height': 720,
        'container': 'isobmff',
        'video_codec': 'h264',
        'has_embedded_cover': True,
    },
    'sample.mkv': {
        'format': 'mkv',
        'duration': 5.0,
        'width': 1280,
        'height': 720,
        'container': 'ebml',
        'video_codec': 'h264',
        'has_embedded_cover': False,
    },
    'sample.webm': {
        'format': 'webm',
        'duration': 4.0,
        'width': 640,
        'height': 360,
        'container': 'ebml',
        'video_codec': 'vp9',
        'has_embedded_cover': False,
    },
    'sample.avi': {
        'format': 'avi',
        'duration': 4.0,
        'width': 1280,
        'height': 720,
        'container': 'riff',
        'video_codec': 'h264',
        'has_embedded_cover': False,
    },
    'sample.mov': {
        'format': 'mov',
        'duration': 3.5,
        'width': 1920,
        'height': 1080,
        'container': 'isobmff',
        'video_codec': 'prores',
        'has_embedded_cover': False,
    },
    'sample.flv': {
        'format': 'flv',
        'duration': 6.0,
        'width': 1920,
        'height': 1080,
        'container': 'flv',
        'video_codec': 'h264',
        'has_embedded_cover': False,
    },
    'sample.wmv': {
        'format': 'wmv',
        'duration': 8.0,
        'width': 1280,
        'height': 720,
        'container': 'asf',
        'video_codec': 'wmv3',
        'has_embedded_cover': False,
    },
}
DURATION_TOLERANCE = 0.05
MAX_COVER_BYTES = 16 * 1024 * 1024
MAX_FRAME_BYTES = 2 * 1024 * 1024
MAX_RESPONSE_LINE_BYTES = 24 * 1024 * 1024
FRAME_MAX_WIDTH = 640
FRAME_SEEKS = (10.0, 3.0, 1.0)

HELLO_TIMEOUT = 10.0
REQUEST_TIMEOUT = 20.0
SHUTDOWN_TIMEOUT = 5.0
HEALTH_TIMEOUT = 30.0

_SEMVER = re.compile(r'\d+\.\d+\.\d+')


class SessionFailure(RuntimeError):
    """会话断言失败（退出码 1）。"""


class EnvironmentProblem(RuntimeError):
    """参数或环境问题（退出码 2）。"""


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise SessionFailure(message)


def require_mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SessionFailure(f'{label} 不是 JSON 对象: {value!r}')
    return value


def require_list(value: object, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise SessionFailure(f'{label} 不是 JSON 数组: {value!r}')
    return value


def require_str(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise SessionFailure(f'{label} 不是字符串: {value!r}')
    return value


def require_strings(value: object, label: str) -> list[str]:
    items = require_list(value, label)
    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise SessionFailure(f'{label} 含非字符串项: {item!r}')
        out.append(item)
    return out


def require_int(value: object, label: str, *, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise SessionFailure(f'{label} 应为不小于 {minimum} 的整数: {value!r}')
    return value


def require_number(value: object, label: str, *, minimum: float = 0.0) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
        or float(value) < minimum
    ):
        raise SessionFailure(f'{label} 应为不小于 {minimum} 的有限数: {value!r}')
    return float(value)


def decode_base64(text: str, label: str) -> bytes:
    try:
        return base64.b64decode(text.encode('ascii'), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SessionFailure(f'{label} 不是合法 base64: {exc}') from exc


# ---------------------------------------------------------------------------
# 合成样本（自写最小容器，不依赖 ffmpeg / 第三方库）
# ---------------------------------------------------------------------------


def tiny_png() -> bytes:
    """1x1 的 RGB PNG；用标准库 zlib 现算，保证样本里的内嵌封面是可解码的真图片。"""
    header = struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b'\x00\x7f\x7f\x7f', 9)
    idat = _png_chunk(b'IDAT', pixels)
    return b'\x89PNG\r\n\x1a\n' + _png_chunk(b'IHDR', header) + idat + _png_chunk(b'IEND', b'')


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)


def _riff_chunk(chunk_id: bytes, payload: bytes) -> bytes:
    out = chunk_id + struct.pack('<I', len(payload)) + payload
    if len(payload) % 2:
        out += b'\x00'
    return out


def build_wav() -> bytes:
    fmt = struct.pack('<HHIIHH', 1, 1, 8000, 16000, 2, 16)
    info_entries = (
        (b'INAM', 'Cubby Sample WAV'),
        (b'IART', 'Cubby'),
        (b'IPRD', 'Cubby Album'),
        (b'ITRK', '7'),
    )
    info = b'INFO' + b''.join(
        _riff_chunk(chunk_id, text.encode('utf-8') + b'\x00') for chunk_id, text in info_entries
    )
    chunks = _riff_chunk(b'fmt ', fmt) + _riff_chunk(b'LIST', info) + _riff_chunk(b'data', bytes(8000))
    return b'RIFF' + struct.pack('<I', 4 + len(chunks)) + b'WAVE' + chunks


def _syncsafe(value: int) -> bytes:
    return bytes(((value >> 21) & 0x7F, (value >> 14) & 0x7F, (value >> 7) & 0x7F, value & 0x7F))


def _id3v23_frame(frame_id: bytes, payload: bytes) -> bytes:
    return frame_id + struct.pack('>I', len(payload)) + b'\x00\x00' + payload


def _id3v23_text(frame_id: bytes, text: str) -> bytes:
    return _id3v23_frame(frame_id, b'\x03' + text.encode('utf-8'))


def _id3v23_tag(frames: Sequence[bytes]) -> bytes:
    body = b''.join(frames)
    return b'ID3\x03\x00\x00' + _syncsafe(len(body)) + body


def _id3_tag(title: str, track: str) -> bytes:
    """ID3v2.3 标签：标题 / 艺术家 / 专辑 / 专辑艺术家 / 曲目号 + 1×1 PNG 的 APIC。"""
    apic_payload = b'\x00' + b'image/png\x00' + b'\x03' + b'\x00' + tiny_png()
    frames = (
        _id3v23_text(b'TIT2', title),
        _id3v23_text(b'TPE1', 'Cubby'),
        _id3v23_text(b'TALB', 'Cubby Album'),
        _id3v23_text(b'TPE2', 'Cubby'),
        _id3v23_text(b'TRCK', track),
        _id3v23_frame(b'APIC', apic_payload),
    )
    return _id3v23_tag(frames)


def build_mp3() -> bytes:
    # MPEG1 Layer III、128 kbps、44.1 kHz、立体声、无填充 → 每帧 417 字节。
    audio = b''.join(b'\xff\xfb\x90\x00' + bytes(413) for _ in range(10))
    return _id3_tag('Cubby Sample MP3', '3/12') + audio


def _flac_block(block_type: int, payload: bytes, *, last: bool) -> bytes:
    header = bytes((block_type | (0x80 if last else 0),)) + len(payload).to_bytes(3, 'big')
    return header + payload


def build_flac() -> bytes:
    stream = bytearray(34)
    stream[0:2] = struct.pack('>H', 4096)
    stream[2:4] = struct.pack('>H', 4096)
    packed = (44100 << 44) | ((2 - 1) << 41) | ((16 - 1) << 36) | 88200
    stream[10:18] = struct.pack('>Q', packed)
    comments = (
        b'TITLE=Cubby Sample FLAC',
        b'ARTIST=Cubby',
        b'ALBUM=Cubby Album',
        b'ALBUMARTIST=Cubby',
        b'TRACKNUMBER=12',
    )
    vendor = b'cubby-session'
    vorbis = (
        struct.pack('<I', len(vendor))
        + vendor
        + struct.pack('<I', len(comments))
        + b''.join(struct.pack('<I', len(item)) + item for item in comments)
    )
    png = tiny_png()
    picture = (
        struct.pack('>I', 3)
        + struct.pack('>I', len(b'image/png'))
        + b'image/png'
        + struct.pack('>I', 0)
        + struct.pack('>IIII', 1, 1, 24, 0)
        + struct.pack('>I', len(png))
        + png
    )
    return (
        b'fLaC'
        + _flac_block(0, bytes(stream), last=False)
        + _flac_block(4, vorbis, last=False)
        + _flac_block(6, picture, last=True)
    )


def _box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack('>I', 8 + len(payload)) + box_type + payload


def _mp4_data_atom(data_type: int, value: bytes) -> bytes:
    return _box(b'data', struct.pack('>II', data_type, 0) + value)


def _mp4_text_item(name: bytes, text: str) -> bytes:
    return _box(name, _mp4_data_atom(1, text.encode('utf-8')))


def _mp4_meta(title: str, track: int, *, with_cover: bool) -> bytes:
    items = [
        _mp4_text_item(b'\xa9nam', title),
        _mp4_text_item(b'\xa9ART', 'Cubby'),
        _mp4_text_item(b'\xa9alb', 'Cubby Album'),
        _mp4_text_item(b'aART', 'Cubby'),
        _box(b'trkn', _mp4_data_atom(0, struct.pack('>HHHH', 0, track, 0, 0))),
    ]
    if with_cover:
        items.append(_box(b'covr', _mp4_data_atom(14, tiny_png())))
    return _box(b'meta', b'\x00\x00\x00\x00' + _box(b'ilst', b''.join(items)))


def _mp4_udta(title: str, track: int, *, with_cover: bool) -> bytes:
    return _box(b'udta', _mp4_meta(title, track, with_cover=with_cover))


def _mp4_mvhd(timescale: int, duration: int) -> bytes:
    payload = bytearray(100)
    payload[12:16] = struct.pack('>I', timescale)
    payload[16:20] = struct.pack('>I', duration)
    return _box(b'mvhd', bytes(payload))


def _mp4_tkhd(width: int, height: int) -> bytes:
    payload = bytearray(84)
    payload[76:80] = struct.pack('>I', width << 16)
    payload[80:84] = struct.pack('>I', height << 16)
    return _box(b'tkhd', bytes(payload))


def _mp4_mdhd(timescale: int, duration: int) -> bytes:
    payload = bytearray(24)
    payload[12:16] = struct.pack('>I', timescale)
    payload[16:20] = struct.pack('>I', duration)
    return _box(b'mdhd', bytes(payload))


def _mp4_hdlr(handler: bytes) -> bytes:
    payload = bytearray(25)
    payload[8:12] = handler
    return _box(b'hdlr', bytes(payload))


def _mp4_stsd_visual(fourcc: bytes, width: int, height: int) -> bytes:
    entry = bytearray(86)
    entry[0:4] = struct.pack('>I', 86)
    entry[4:8] = fourcc
    entry[32:34] = struct.pack('>H', width)
    entry[34:36] = struct.pack('>H', height)
    return _box(b'stsd', struct.pack('>II', 0, 1) + bytes(entry))


def _mp4_video_track(fourcc: bytes, width: int, height: int, timescale: int, duration: int) -> bytes:
    stbl = _box(b'stbl', _mp4_stsd_visual(fourcc, width, height))
    minf = _box(b'minf', stbl)
    mdia = _box(b'mdia', _mp4_mdhd(timescale, duration) + _mp4_hdlr(b'vide') + minf)
    return _box(b'trak', _mp4_tkhd(width, height) + mdia)


def _ftyp(brand: bytes) -> bytes:
    return _box(b'ftyp', brand + struct.pack('>I', 0) + b'mp42isom')


def build_m4a() -> bytes:
    moov = _box(
        b'moov',
        _mp4_mvhd(1000, 3000) + _mp4_udta('Cubby Sample M4A', 5, with_cover=True),
    )
    return _ftyp(b'M4A ') + moov + _box(b'mdat', bytes(32))


def build_mp4() -> bytes:
    moov = _box(
        b'moov',
        _mp4_mvhd(1000, 5000)
        + _mp4_video_track(b'avc1', 1280, 720, 1000, 5000)
        + _mp4_udta('Cubby Sample MP4', 1, with_cover=True),
    )
    return _ftyp(b'isom') + moov + _box(b'mdat', bytes(64))


def build_mov() -> bytes:
    moov = _box(
        b'moov',
        _mp4_mvhd(1000, 3500)
        + _mp4_video_track(b'apcn', 1920, 1080, 1000, 3500)
        + _mp4_udta('Cubby Sample MOV', 1, with_cover=True),
    )
    return _ftyp(b'qt  ') + moov + _box(b'mdat', bytes(16))


def _adts_frame(frame_length: int) -> bytes:
    """AAC-LC、44.1 kHz、立体声的 ADTS 帧（保护位为 1，无 CRC）。"""
    header = bytes((
        0xFF,
        0xF1,
        0x50,
        ((2 & 0x03) << 6) | ((frame_length >> 11) & 0x03),
        (frame_length >> 3) & 0xFF,
        ((frame_length & 0x07) << 5) | 0x1F,
        0xFC,
    ))
    return header + bytes(frame_length - 7)


def build_aac() -> bytes:
    audio = b''.join(_adts_frame(100) for _ in range(10))
    return _id3_tag('Cubby Sample AAC', '8/12') + audio


def _ogg_crc(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
    return crc


def _ogg_page(header_type: int, granule: int, sequence: int, packet: bytes) -> bytes:
    lacing = bytearray()
    remaining = len(packet)
    while remaining >= 255:
        lacing.append(255)
        remaining -= 255
    lacing.append(remaining)
    page = bytearray()
    page += b'OggS' + bytes((0, header_type)) + struct.pack('<QII', granule, 1, sequence)
    page += b'\x00\x00\x00\x00' + bytes((len(lacing),)) + bytes(lacing) + packet
    page[22:26] = struct.pack('<I', _ogg_crc(bytes(page)))
    return bytes(page)


def _vorbis_comment_block(entries: Sequence[tuple[str, str]]) -> bytes:
    vendor = b'cubby-session'
    out = struct.pack('<I', len(vendor)) + vendor + struct.pack('<I', len(entries))
    for key, value in entries:
        entry = f'{key}={value}'.encode('utf-8')
        out += struct.pack('<I', len(entry)) + entry
    return out


def _vorbis_comment_entries(title: str, track: str) -> tuple[tuple[str, str], ...]:
    return (
        ('TITLE', title),
        ('ARTIST', 'Cubby'),
        ('ALBUM', 'Cubby Album'),
        ('ALBUMARTIST', 'Cubby'),
        ('TRACKNUMBER', track),
    )


def build_ogg() -> bytes:
    identification = (
        b'\x01vorbis'
        + struct.pack('<I', 0)
        + bytes((2,))
        + struct.pack('<I', 44_100)
        + bytes(12)
        + bytes((0xB8, 0x01))
    )
    comment = b'\x03vorbis' + _vorbis_comment_block(_vorbis_comment_entries('Cubby Sample OGG', '6/12')) + b'\x01'
    return (
        _ogg_page(0x02, 0, 0, identification)
        + _ogg_page(0x00, 0, 1, comment)
        + _ogg_page(0x00, 0, 2, b'\x05vorbissetup')
        + _ogg_page(0x04, 88_200, 3, b'audio')
    )


def build_opus() -> bytes:
    opus_head = (
        b'OpusHead'
        + bytes((1, 2))
        + struct.pack('<H', 312)
        + struct.pack('<I', 48_000)
        + b'\x00\x00'
        + bytes((0,))
    )
    tags = b'OpusTags' + _vorbis_comment_block(_vorbis_comment_entries('Cubby Sample OPUS', '9/12'))
    return (
        _ogg_page(0x02, 0, 0, opus_head)
        + _ogg_page(0x00, 0, 1, tags)
        + _ogg_page(0x04, 96_312, 2, b'audio')
    )


_ASF_HEADER_GUID = bytes.fromhex('3026b2758e66cf11a6d900aa0062ce6c')
_ASF_FILE_PROPERTIES_GUID = bytes.fromhex('a1dcab8c47a9cf118ee400c00c205365')
_ASF_STREAM_PROPERTIES_GUID = bytes.fromhex('9107dcb7b7a9cf118ee600c00c205365')
_ASF_CONTENT_DESCRIPTION_GUID = bytes.fromhex('3326b2758e66cf11a6d900aa0062ce6c')
_ASF_EXTENDED_CONTENT_DESCRIPTION_GUID = bytes.fromhex('40a4d0d207e3d21197f000a0c95ea850')
_ASF_VIDEO_MEDIA_GUID = bytes.fromhex('c0ef19bc4d5bcf11a8fd00805f5c442b')


def _asf_object(guid: bytes, payload: bytes) -> bytes:
    return guid + struct.pack('<Q', 24 + len(payload)) + payload


def _asf_header(children: Sequence[bytes]) -> bytes:
    payload = struct.pack('<I', len(children)) + b'\x01\x02' + b''.join(children)
    return _asf_object(_ASF_HEADER_GUID, payload)


def _asf_file_properties(play_duration: int, preroll: int) -> bytes:
    payload = bytearray(80)
    payload[40:48] = struct.pack('<Q', play_duration)
    payload[56:64] = struct.pack('<Q', preroll)
    return _asf_object(_ASF_FILE_PROPERTIES_GUID, bytes(payload))


def _utf16le(text: str) -> bytes:
    return text.encode('utf-16-le') + b'\x00\x00'


def _asf_content_description(title: str, author: str) -> bytes:
    title_bytes = _utf16le(title)
    author_bytes = _utf16le(author)
    payload = (
        struct.pack('<HHHHH', len(title_bytes), len(author_bytes), 0, 0, 0)
        + title_bytes
        + author_bytes
    )
    return _asf_object(_ASF_CONTENT_DESCRIPTION_GUID, payload)


def _asf_extended_content_description(entries: Sequence[tuple[str, int, bytes]]) -> bytes:
    payload = bytearray(struct.pack('<H', len(entries)))
    for name, data_type, value in entries:
        name_bytes = _utf16le(name)
        payload += struct.pack('<H', len(name_bytes)) + name_bytes
        payload += struct.pack('<HH', data_type, len(value)) + value
    return _asf_object(_ASF_EXTENDED_CONTENT_DESCRIPTION_GUID, bytes(payload))


def _asf_video_stream(width: int, height: int, fourcc: bytes) -> bytes:
    type_specific = bytearray(40)
    type_specific[0:4] = struct.pack('<I', 40)
    type_specific[4:8] = struct.pack('<i', width)
    type_specific[8:12] = struct.pack('<i', height)
    type_specific[12:14] = struct.pack('<H', 1)
    type_specific[14:16] = struct.pack('<H', 24)
    type_specific[16:20] = fourcc
    payload = (
        _ASF_VIDEO_MEDIA_GUID
        + bytes(16)
        + struct.pack('<Q', 0)
        + struct.pack('<I', len(type_specific))
        + struct.pack('<I', 0)
        + struct.pack('<H', 0)
        + struct.pack('<I', 0)
        + bytes(type_specific)
    )
    return _asf_object(_ASF_STREAM_PROPERTIES_GUID, payload)


def build_wma() -> bytes:
    return _asf_header((
        _asf_file_properties(35_000_000, 500),
        _asf_content_description('Cubby Sample WMA', 'Cubby'),
        _asf_extended_content_description((
            ('WM/AlbumTitle', 0, _utf16le('Cubby Album')),
            ('WM/AlbumArtist', 0, _utf16le('Cubby')),
            ('WM/TrackNumber', 3, struct.pack('<I', 11)),
        )),
    ))


def build_wmv() -> bytes:
    return _asf_header((
        _asf_file_properties(85_000_000, 500),
        _asf_video_stream(1280, 720, b'WMV3'),
    ))


def _apev2_tag(entries: Sequence[tuple[str, str]]) -> bytes:
    items = bytearray()
    for key, value in entries:
        data = value.encode('utf-8')
        items += struct.pack('<II', len(data), 0) + key.encode('ascii') + b'\x00' + data
    footer = (
        b'APETAGEX'
        + struct.pack('<IIII', 2000, len(items) + 32, len(entries), 0)
        + bytes(8)
    )
    return bytes(items) + footer


def build_ape() -> bytes:
    header = bytearray()
    header += b'MAC ' + struct.pack('<HH', 3990, 0) + struct.pack('<II', 52, 24)
    header += struct.pack('<5I', 0, 0, 0, 0, 0) + bytes(16)
    header += struct.pack('<HHIIIHHI', 2000, 0, 73_728, 16_384, 3, 16, 2, 44_100)
    tag = _apev2_tag((
        ('Title', 'Cubby Sample APE'),
        ('Artist', 'Cubby'),
        ('Album', 'Cubby Album'),
        ('Album Artist', 'Cubby'),
        ('Track', '8/12'),
    ))
    return bytes(header) + tag


def build_wv() -> bytes:
    header = b'wvpk' + struct.pack('<IHBBIIIII', 24, 0x410, 0, 0, 88_200, 0, 44_100, 9 << 23, 0)
    tag = _apev2_tag((
        ('Title', 'Cubby Sample WV'),
        ('Artist', 'Cubby'),
        ('Album', 'Cubby Album'),
        ('Album Artist', 'Cubby'),
        ('Track', '10/12'),
    ))
    return header + tag


def _ebml_size(value: int) -> bytes:
    for length in range(1, 9):
        if value < (1 << (7 * length)) - 1:
            return ((1 << (7 * length)) | value).to_bytes(length, 'big')
    raise ValueError('EBML size too large')


def _ebml_element(element_id: bytes, payload: bytes) -> bytes:
    return element_id + _ebml_size(len(payload)) + payload


def _ebml_uint(element_id: bytes, value: int) -> bytes:
    data = value.to_bytes(max(1, (value.bit_length() + 7) // 8), 'big')
    return _ebml_element(element_id, data)


def _ebml_string(element_id: bytes, text: str) -> bytes:
    return _ebml_element(element_id, text.encode('utf-8'))


def _ebml_simple_video(doc_type: str, duration: float, codec: str, width: int, height: int) -> bytes:
    header = _ebml_element(
        b'\x1a\x45\xdf\xa3',
        _ebml_uint(b'\x42\x86', 1)
        + _ebml_uint(b'\x42\xf7', 1)
        + _ebml_uint(b'\x42\xf2', 4)
        + _ebml_uint(b'\x42\xf3', 8)
        + _ebml_string(b'\x42\x82', doc_type)
        + _ebml_uint(b'\x42\x87', 4)
        + _ebml_uint(b'\x42\x85', 2),
    )
    info = _ebml_element(
        b'\x15\x49\xa9\x66',
        _ebml_uint(b'\x2a\xd7\xb1', 1_000_000)
        + _ebml_element(b'\x44\x89', struct.pack('>d', duration))
        + _ebml_uint(b'\x73\xc5', 1),
    )
    video = _ebml_uint(b'\xb0', width) + _ebml_uint(b'\xba', height)
    track = (
        _ebml_uint(b'\xd7', 1)
        + _ebml_uint(b'\x83', 1)
        + _ebml_string(b'\x86', codec)
        + _ebml_element(b'\xe0', video)
    )
    tracks = _ebml_element(b'\x16\x54\xae\x6b', _ebml_element(b'\xae', track))
    segment = _ebml_element(b'\x18\x53\x80\x67', info + tracks)
    return header + segment


def build_mkv() -> bytes:
    return _ebml_simple_video('matroska', 5000.0, 'V_MPEG4/ISO/AVC', 1280, 720)


def build_webm() -> bytes:
    return _ebml_simple_video('webm', 4000.0, 'V_VP9', 640, 360)


def _riff_list(list_type: bytes, children: Sequence[bytes]) -> bytes:
    return _riff_chunk(b'LIST', list_type + b''.join(children))


def build_avi() -> bytes:
    avih_payload = bytearray(56)
    avih_payload[0:4] = struct.pack('<I', 40_000)
    avih_payload[16:20] = struct.pack('<I', 100)
    avih_payload[24:28] = struct.pack('<I', 1)
    avih_payload[32:36] = struct.pack('<I', 1280)
    avih_payload[36:40] = struct.pack('<I', 720)
    avih = _riff_chunk(b'avih', bytes(avih_payload))
    strh_payload = bytearray(48)
    strh_payload[0:4] = b'vids'
    strh_payload[4:8] = b'H264'
    strh_payload[20:24] = struct.pack('<I', 1)
    strh_payload[24:28] = struct.pack('<I', 25)
    strh_payload[32:36] = struct.pack('<I', 100)
    strh = _riff_chunk(b'strh', bytes(strh_payload))
    strf_payload = bytearray(40)
    strf_payload[0:4] = struct.pack('<I', 40)
    strf_payload[4:8] = struct.pack('<I', 1280)
    strf_payload[8:12] = struct.pack('<I', 720)
    strf_payload[12:14] = struct.pack('<H', 1)
    strf_payload[14:16] = struct.pack('<H', 24)
    strf_payload[16:20] = b'H264'
    strf = _riff_chunk(b'strf', bytes(strf_payload))
    hdrl = _riff_list(b'hdrl', (avih, _riff_list(b'strl', (strh, strf))))
    movi = _riff_list(b'movi', (_riff_chunk(b'00dc', bytes(16)),))
    body = b'AVI ' + hdrl + movi
    return b'RIFF' + struct.pack('<I', len(body)) + body


def _flv_tag(tag_type: int, timestamp: int, data: bytes) -> bytes:
    header = (
        bytes((tag_type,))
        + len(data).to_bytes(3, 'big')
        + timestamp.to_bytes(3, 'big')
        + bytes(((timestamp >> 24) & 0xFF, 0, 0, 0))
    )
    return header + data + struct.pack('>I', 11 + len(data))


def _amf0_string(text: str) -> bytes:
    return struct.pack('>H', len(text)) + text.encode('utf-8')


def build_flv() -> bytes:
    entries = (('duration', 6.0), ('width', 1920.0), ('height', 1080.0), ('videocodecid', 7.0))
    metadata = bytearray(b'\x02' + _amf0_string('onMetaData') + b'\x08' + struct.pack('>I', len(entries)))
    for key, value in entries:
        metadata += _amf0_string(key) + b'\x00' + struct.pack('>d', value)
    metadata += b'\x00\x00\x09'
    header = b'FLV\x01\x05' + struct.pack('>I', 9) + struct.pack('>I', 0)
    return (
        header
        + _flv_tag(18, 0, bytes(metadata))
        + _flv_tag(9, 0, b'\x17\x00\x00\x00\x00')
        + _flv_tag(8, 40, b'\xaf\x00')
    )


SAMPLE_BUILDERS = {
    'sample.wav': build_wav,
    'sample.mp3': build_mp3,
    'sample.flac': build_flac,
    'sample.m4a': build_m4a,
    'sample.aac': build_aac,
    'sample.ogg': build_ogg,
    'sample.opus': build_opus,
    'sample.wma': build_wma,
    'sample.ape': build_ape,
    'sample.wv': build_wv,
    'sample.mp4': build_mp4,
    'sample.mkv': build_mkv,
    'sample.webm': build_webm,
    'sample.avi': build_avi,
    'sample.mov': build_mov,
    'sample.flv': build_flv,
    'sample.wmv': build_wmv,
}


def prepare_samples(samples_arg: str | None, no_generate: bool) -> tuple[Path, dict[str, bool]]:
    """准备样本目录；返回（目录, 每个样本是否本次生成）。"""
    generated: dict[str, bool] = {}
    if samples_arg is None:
        directory = Path(tempfile.mkdtemp(prefix='cubby-kernel-samples-'))
        print(f'INFO  samples: 未指定 --samples，使用临时目录 {directory}')
    else:
        raw = Path(samples_arg).expanduser()
        directory = raw if raw.is_absolute() else (Path.cwd() / raw)
        if directory.exists() and not directory.is_dir():
            raise EnvironmentProblem(f'--samples 不是目录: {directory}')

    if no_generate:
        if not directory.is_dir():
            raise EnvironmentProblem(f'--no-generate 要求样本目录已存在: {directory}')
        missing = [name for name in SAMPLE_NAMES if not (directory / name).is_file()]
        if missing:
            raise EnvironmentProblem(
                f'--no-generate 下缺少样本: {", ".join(missing)}（目录 {directory}）'
            )
        for name in SAMPLE_NAMES:
            generated[name] = False
        print(f'INFO  samples: 使用已有样本目录 {directory}（--no-generate，不生成）')
        return directory, generated

    directory.mkdir(parents=True, exist_ok=True)
    for name in SAMPLE_NAMES:
        target = directory / name
        if target.exists() and not target.is_file():
            raise EnvironmentProblem(f'样本路径已存在但不是文件: {target}')
        if target.is_file():
            generated[name] = False
            continue
        target.write_bytes(SAMPLE_BUILDERS[name]())
        generated[name] = True
    made = [name for name in SAMPLE_NAMES if generated[name]]
    reused = [name for name in SAMPLE_NAMES if not generated[name]]
    print(
        f'INFO  samples: 目录 {directory}；生成 {", ".join(made) or "无"}；复用 {", ".join(reused) or "无"}'
    )
    return directory, generated


# ---------------------------------------------------------------------------
# 内核进程客户端（读线程 + 每请求 id 关联）
# ---------------------------------------------------------------------------


class KernelClient:
    """拉起真实内核二进制，按行发 JSON 请求、按 id 收响应。"""

    def __init__(self, binary: Path) -> None:
        self._process: subprocess.Popen[bytes] = subprocess.Popen(
            [str(binary)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=tempfile.gettempdir(),
        )
        if (
            self._process.stdin is None
            or self._process.stdout is None
            or self._process.stderr is None
        ):
            self._process.kill()
            raise EnvironmentProblem('无法建立内核的 stdin/stdout/stderr 管道')
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._stderr_tail: deque[str] = deque(maxlen=40)
        self._next_id = 0
        self._stdin_closed = False
        self._reader = threading.Thread(
            target=self._read_stdout, name='kernel-session-stdout', daemon=True
        )
        self._reader.start()
        self._stderr_reader = threading.Thread(
            target=self._drain_stderr, name='kernel-session-stderr', daemon=True
        )
        self._stderr_reader.start()

    # ---- 后台读线程 ----

    def _read_stdout(self) -> None:
        stream = self._process.stdout
        if stream is None:
            self._lines.put(None)
            return
        try:
            while True:
                line = stream.readline()
                if not line:
                    break
                self._lines.put(line)
        except OSError:
            pass
        finally:
            self._lines.put(None)

    def _drain_stderr(self) -> None:
        stream = self._process.stderr
        if stream is None:
            return
        try:
            while True:
                line = stream.readline()
                if not line:
                    break
                text = line.decode('utf-8', errors='replace').rstrip('\r\n')
                if not text:
                    continue
                self._stderr_tail.append(text)
                print(f'[kernel] {text}', file=sys.stderr)
        except OSError:
            pass

    # ---- 消息收发 ----

    def read_hello(self, timeout: float = HELLO_TIMEOUT) -> dict[str, Any]:
        message = self._next_message(timeout)
        expect(
            message.get('event') == 'hello',
            f'内核第一行不是 hello 事件: {message!r}',
        )
        return message

    def send(self, method: str, params: dict[str, Any] | None = None) -> int:
        self._next_id += 1
        request_id = self._next_id
        body = {'id': request_id, 'method': method, 'params': {} if params is None else params}
        line = json.dumps(body, ensure_ascii=False, allow_nan=False)
        stream = self._process.stdin
        if stream is None or self._stdin_closed:
            raise SessionFailure('内核 stdin 已关闭')
        try:
            stream.write(line.encode('utf-8') + b'\n')
            stream.flush()
        except (BrokenPipeError, OSError) as exc:
            raise SessionFailure(f'写入内核 stdin 失败: {exc}') from exc
        return request_id

    def collect(self, wanted: Sequence[int], timeout: float = REQUEST_TIMEOUT) -> dict[int, dict[str, Any]]:
        """收齐这些 id 的响应（允许乱序）；事件或清单外的响应都判失败。"""
        wanted_set = set(wanted)
        received: dict[int, dict[str, Any]] = {}
        deadline = time.monotonic() + timeout
        while len(received) < len(wanted_set):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                missing = sorted(wanted_set - set(received))
                raise SessionFailure(f'等待内核响应超时（未收到 id={missing}）')
            message = self._next_message(remaining)
            if 'event' in message:
                raise SessionFailure(f'收到意外事件: {message!r}')
            message_id = message.get('id')
            if (
                not isinstance(message_id, int)
                or isinstance(message_id, bool)
                or message_id not in wanted_set
            ):
                raise SessionFailure(f'收到未请求的响应: {message!r}')
            received[message_id] = message
        return received

    def request(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = REQUEST_TIMEOUT
    ) -> dict[str, Any]:
        request_id = self.send(method, params)
        return self.collect([request_id], timeout)[request_id]

    def _next_message(self, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SessionFailure('等待内核消息超时')
            try:
                raw = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise SessionFailure('等待内核消息超时') from None
            if raw is None:
                raise SessionFailure(f'内核 stdout 已关闭（退出码 {self.exit_code()}）')
            if len(raw) > MAX_RESPONSE_LINE_BYTES + 1:
                raise SessionFailure(f'内核响应行超长（{len(raw)} 字节，上限 {MAX_RESPONSE_LINE_BYTES}）')
            try:
                text = raw.decode('utf-8')
                message = json.loads(text)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SessionFailure(f'内核输出不是合法 UTF-8 JSON 行: {exc}') from exc
            if not isinstance(message, dict):
                raise SessionFailure(f'内核输出不是 JSON 对象: {text[:200]!r}')
            return message

    # ---- 进程收尾 ----

    def close_stdin(self) -> None:
        if self._process.stdin is not None and not self._stdin_closed:
            self._stdin_closed = True
            try:
                self._process.stdin.close()
            except OSError:
                pass

    def wait_exit(self, timeout: float) -> int:
        try:
            return self._process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise SessionFailure(f'内核未在 {timeout:.1f}s 内退出') from exc

    def exit_code(self) -> int | None:
        return self._process.returncode

    def stderr_tail(self) -> str:
        return '\n'.join(self._stderr_tail)

    def terminate(self) -> None:
        if self._process.poll() is None:
            self._process.kill()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        self.close_stdin()


# ---------------------------------------------------------------------------
# 结果断言
# ---------------------------------------------------------------------------


def check_hello(hello: dict[str, Any], *, expect_frame: bool, expect_no_decoder: bool) -> None:
    expect(hello.get('protocol') == PROTOCOL_MAJOR, f'hello.protocol 应为 {PROTOCOL_MAJOR}: {hello.get("protocol")!r}')
    require_int(hello.get('protocol_minor'), 'hello.protocol_minor', minimum=0)
    version = require_str(hello.get('version'), 'hello.version')
    expect(_SEMVER.fullmatch(version) is not None, f'hello.version 不是 semver: {version!r}')
    platform_name = require_str(hello.get('platform'), 'hello.platform')
    expect(platform_name in SUPPORTED_PLATFORMS, f'hello.platform 不是受支持的平台键: {platform_name!r}')
    if expect_no_decoder and platform_name == 'windows-x86_64':
        raise SessionFailure(
            '--expect-no-decoder 不再适用于 Windows（Media Foundation / Shell 缩略图解码器已实装）；'
            '请用真实 H.264 样本 + --expect-frame --no-generate')
    methods = require_strings(hello.get('methods'), 'hello.methods')
    missing_methods = [method for method in REQUIRED_METHODS if method not in methods]
    expect(not missing_methods, f'hello.methods 缺少方法: {missing_methods}')
    expect('hello' not in methods, 'hello 是事件，不应进入 methods')
    features = require_strings(hello.get('features'), 'hello.features')
    for feature in FEATURES_REQUIRED:
        expect(feature in features, f'hello.features 缺少 {feature}')

    capabilities = require_mapping(hello.get('capabilities'), 'hello.capabilities')
    parsers = require_mapping(capabilities.get('parsers'), 'capabilities.parsers')
    audio_exts: set[str] = set()
    for entry in require_list(parsers.get('audio'), 'parsers.audio'):
        record = require_mapping(entry, 'parsers.audio[]')
        ext = require_str(record.get('ext'), 'parsers.audio[].ext')
        audio_exts.add(ext)
        if ext in AUDIO_EXTS_REQUIRED:
            fields = require_strings(record.get('fields'), f'parsers.audio[{ext}].fields')
            missing = [field for field in AUDIO_TAG_FIELDS if field not in fields]
            expect(not missing, f'parsers.audio[{ext}].fields 缺少 {missing}')
    missing_exts = [ext for ext in AUDIO_EXTS_REQUIRED if ext not in audio_exts]
    expect(not missing_exts, f'parsers.audio 缺少扩展名: {missing_exts}')

    video_exts: set[str] = set()
    for entry in require_list(parsers.get('video'), 'parsers.video'):
        record = require_mapping(entry, 'parsers.video[]')
        ext = require_str(record.get('ext'), 'parsers.video[].ext')
        video_exts.add(ext)
        if ext in VIDEO_EXTS_REQUIRED:
            fields = require_strings(record.get('fields'), f'parsers.video[{ext}].fields')
            missing = [field for field in VIDEO_INFO_FIELDS if field not in fields]
            expect(not missing, f'parsers.video[{ext}].fields 缺少 {missing}')
    missing_video = [ext for ext in VIDEO_EXTS_REQUIRED if ext not in video_exts]
    expect(not missing_video, f'parsers.video 缺少扩展名: {missing_video}')

    cover_exts = require_strings(parsers.get('embedded_cover'), 'parsers.embedded_cover')
    missing_cover = [ext for ext in EMBEDDED_COVER_EXTS if ext not in cover_exts]
    expect(not missing_cover, f'parsers.embedded_cover 缺少扩展名: {missing_cover}')

    decoders = require_mapping(capabilities.get('decoders'), 'capabilities.decoders')
    video_frame = require_list(decoders.get('video_frame'), 'decoders.video_frame')
    for entry in video_frame:
        record = require_mapping(entry, 'decoders.video_frame[]')
        require_str(record.get('name'), 'decoders.video_frame[].name')
        require_strings(record.get('containers'), 'decoders.video_frame[].containers')
    if expect_no_decoder:
        expect(video_frame == [], f'--expect-no-decoder 要求 decoders.video_frame 为空: {video_frame!r}')
    if expect_frame:
        expect(len(video_frame) > 0, '--expect-frame 要求 capabilities.decoders.video_frame 非空')


def check_audio_result(
    result: dict[str, Any], sample: str, generated: bool, declared_fields: Sequence[str]
) -> None:
    for field in AUDIO_RESULT_FIELDS:
        expect(field in result, f'parse_audio 结果缺少字段 {field}（{sample}）: {sorted(result)}')
    for field in declared_fields:
        expect(field in result, f'parse_audio 结果缺少能力表声明的字段 {field}（{sample}）: {sorted(result)}')
    expected_format = AUDIO_SAMPLE_FORMATS[sample]
    expect(result['format'] == expected_format, f'parse_audio.format 应为 {expected_format}（{sample}）: {result["format"]!r}')
    for field in ('title', 'artist', 'album', 'album_artist'):
        value = result[field]
        expect(value is None or isinstance(value, str), f'parse_audio.{field} 类型不对（{sample}）: {value!r}')
    track = result['track']
    expect(
        track is None or (isinstance(track, int) and not isinstance(track, bool) and track >= 0),
        f'parse_audio.track 应为非负整数或 null（{sample}）: {track!r}',
    )
    duration = result['duration']
    expect(
        duration is None
        or (
            isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            and math.isfinite(float(duration))
            and float(duration) >= 0.0
        ),
        f'parse_audio.duration 应为非负有限数或 null（{sample}）: {duration!r}',
    )
    expect(isinstance(result['has_cover'], bool), f'parse_audio.has_cover 应为布尔（{sample}）: {result["has_cover"]!r}')
    if not generated:
        return
    expected = GENERATED_AUDIO_EXPECTATIONS[sample]
    for field in ('title', 'artist', 'album', 'album_artist', 'track', 'has_cover'):
        expect(
            result[field] == expected[field],
            f'parse_audio.{field} 与生成样本不一致（{sample}）: {result[field]!r} != {expected[field]!r}',
        )
    expect(isinstance(duration, (int, float)), f'生成样本的 duration 不应为 null（{sample}）')
    assert isinstance(duration, (int, float))  # 仅供类型检查器收敛
    expect(
        abs(float(duration) - float(expected['duration'])) <= DURATION_TOLERANCE,
        f'parse_audio.duration 与生成样本不一致（{sample}）: {float(duration)} != {expected["duration"]}',
    )


def check_video_result(
    result: dict[str, Any], sample: str, generated: bool, declared_fields: Sequence[str]
) -> None:
    for field in VIDEO_RESULT_FIELDS:
        expect(field in result, f'probe_video 结果缺少字段 {field}（{sample}）: {sorted(result)}')
    for field in declared_fields:
        expect(field in result, f'probe_video 结果缺少能力表声明的字段 {field}（{sample}）: {sorted(result)}')
    expected_format = VIDEO_SAMPLE_FORMATS[sample]
    expect(result['format'] == expected_format, f'probe_video.format 应为 {expected_format}（{sample}）: {result["format"]!r}')
    expected_container = VIDEO_SAMPLE_CONTAINERS[sample]
    expect(
        result['container'] == expected_container,
        f'probe_video.container 应为 {expected_container}（{sample}）: {result["container"]!r}',
    )
    duration = result['duration']
    expect(
        duration is None
        or (
            isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            and math.isfinite(float(duration))
            and float(duration) >= 0.0
        ),
        f'probe_video.duration 应为非负有限数或 null（{sample}）: {duration!r}',
    )
    for field in ('width', 'height'):
        value = result[field]
        expect(
            value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= 0),
            f'probe_video.{field} 应为非负整数或 null（{sample}）: {value!r}',
        )
    codec = result['video_codec']
    expect(codec is None or isinstance(codec, str), f'probe_video.video_codec 应为字符串或 null（{sample}）: {codec!r}')
    expect(isinstance(result['has_embedded_cover'], bool), f'probe_video.has_embedded_cover 应为布尔（{sample}）: {result["has_embedded_cover"]!r}')
    if not generated:
        return
    expected = GENERATED_VIDEO_EXPECTATIONS[sample]
    for field in VIDEO_INFO_FIELDS:
        value = expected[field]
        if field == 'duration':
            expect(isinstance(duration, (int, float)), f'生成样本的 probe_video.duration 不应为 null（{sample}）')
            assert isinstance(duration, (int, float))
            expect(
                abs(float(duration) - float(value)) <= DURATION_TOLERANCE,
                f'probe_video.duration 与生成样本不一致（{sample}）: {float(duration)} != {value}',
            )
        else:
            expect(
                result[field] == value,
                f'probe_video.{field} 与生成样本不一致（{sample}）: {result[field]!r} != {value!r}',
            )


def check_cover_response(response: dict[str, Any], sample: str, *, generated: bool, png: bytes) -> None:
    expect(response.get('ok') is True, f'extract_cover 失败（{sample}）: {response.get("error")!r}')
    result = response.get('result')
    if generated:
        record = require_mapping(result, f'extract_cover.result（{sample}）')
        expect(record.get('mime') == 'image/png', f'extract_cover.mime 应为 image/png（{sample}）: {record.get("mime")!r}')
        encoded = require_str(record.get('data_b64'), f'extract_cover.data_b64（{sample}）')
        data = decode_base64(encoded, f'extract_cover.data_b64（{sample}）')
        expect(data == png, f'extract_cover 字节与生成样本内的封面不一致（{sample}）')
        return
    if result is None:
        return
    record = require_mapping(result, f'extract_cover.result（{sample}）')
    encoded = require_str(record.get('data_b64'), f'extract_cover.data_b64（{sample}）')
    require_str(record.get('mime'), f'extract_cover.mime（{sample}）')
    data = decode_base64(encoded, f'extract_cover.data_b64（{sample}）')
    expect(0 < len(data) <= MAX_COVER_BYTES, f'extract_cover 字节数越界（{sample}）: {len(data)}')


def check_frame_response(
    response: dict[str, Any], *, expect_frame: bool, expect_no_decoder: bool
) -> str:
    """按开关断言 extract_frame 的结果，返回一行摘要。"""
    error = response.get('error')
    if expect_no_decoder:
        expect(response.get('ok') is False, f'--expect-no-decoder 要求 extract_frame 失败: {response!r}')
        record = require_mapping(error, 'extract_frame.error')
        code = record.get('code')
        expect(code == 'decoder_unavailable', f'extract_frame.error.code 应为 decoder_unavailable: {code!r}')
        return 'decoder_unavailable'
    if expect_frame:
        expect(response.get('ok') is True, f'--expect-frame 要求 extract_frame 成功: {response!r}')
        result = require_mapping(response.get('result'), 'extract_frame.result')
        encoded = require_str(result.get('data_b64'), 'extract_frame.data_b64')
        expect(result.get('mime') == 'image/jpeg', f'extract_frame.mime 应为 image/jpeg: {result.get("mime")!r}')
        width = require_int(result.get('width'), 'extract_frame.width', minimum=1)
        height = require_int(result.get('height'), 'extract_frame.height', minimum=1)
        seek = require_number(result.get('seek'), 'extract_frame.seek')
        expect(any(abs(seek - candidate) < 1e-9 for candidate in FRAME_SEEKS), f'extract_frame.seek 不在请求的 seeks 里: {seek}')
        decoder = require_str(result.get('decoder'), 'extract_frame.decoder')
        expect(decoder != '', 'extract_frame.decoder 不应为空串')
        expect(width <= FRAME_MAX_WIDTH, f'extract_frame.width 超过 max_width={FRAME_MAX_WIDTH}: {width}')
        data = decode_base64(encoded, 'extract_frame.data_b64')
        expect(0 < len(data) <= MAX_FRAME_BYTES, f'extract_frame 字节数越界: {len(data)}')
        expect(data[:2] == b'\xff\xd8', 'extract_frame.data 不是 JPEG（缺少 SOI）')
        return f'frame {width}x{height} seek={seek} decoder={decoder} bytes={len(data)}'
    if response.get('ok') is True:
        return '未断言（ok）'
    record = error if isinstance(error, dict) else {}
    return f'未断言（{record.get("code", "error")}）'


# ---------------------------------------------------------------------------
# 协议会话
# ---------------------------------------------------------------------------


def run_protocol_session(
    binary: Path,
    samples_dir: Path,
    generated: dict[str, bool],
    *,
    expect_frame: bool,
    expect_no_decoder: bool,
) -> None:
    png = tiny_png()
    client = KernelClient(binary)
    try:
        hello = client.read_hello()
        check_hello(hello, expect_frame=expect_frame, expect_no_decoder=expect_no_decoder)
        print(
            f'PASS  hello: protocol {hello["protocol"]}.{hello["protocol_minor"]} '
            f'version {hello["version"]} platform {hello["platform"]}'
        )

        capabilities_response = client.request('capabilities')
        expect(capabilities_response.get('ok') is True, f'capabilities 失败: {capabilities_response.get("error")!r}')
        capabilities_result = require_mapping(capabilities_response.get('result'), 'capabilities.result')
        expected_capabilities = dict(hello)
        expected_capabilities.pop('event', None)
        expect(
            capabilities_result == expected_capabilities,
            'capabilities.result 与 hello 去掉 event 后不一致',
        )
        print('PASS  capabilities: 与 hello 同构')

        parsers = require_mapping(
            require_mapping(hello.get('capabilities'), 'hello.capabilities').get('parsers'),
            'capabilities.parsers',
        )
        audio_entries: list[tuple[str, list[str]]] = []
        for entry in require_list(parsers.get('audio'), 'parsers.audio'):
            record = require_mapping(entry, 'parsers.audio[]')
            ext = require_str(record.get('ext'), 'parsers.audio[].ext')
            fields = require_strings(record.get('fields'), f'parsers.audio[{ext}].fields')
            audio_entries.append((ext, fields))
        video_entries: list[tuple[str, list[str]]] = []
        for entry in require_list(parsers.get('video'), 'parsers.video'):
            record = require_mapping(entry, 'parsers.video[]')
            ext = require_str(record.get('ext'), 'parsers.video[].ext')
            fields = require_strings(record.get('fields'), f'parsers.video[{ext}].fields')
            video_entries.append((ext, fields))
        cover_exts = require_strings(parsers.get('embedded_cover'), 'parsers.embedded_cover')

        for ext, fields in audio_entries:
            name = f'sample{ext}'
            path = samples_dir / name
            expect(path.is_file(), f'能力表声明了音频扩展名 {ext}，样本目录缺少 {name}: {samples_dir}')
            expect(name in generated, f'样本 {name} 不在样本清单里（能力表声明了 {ext}）')
            response = client.request('parse_audio', {'path': str(path)})
            expect(response.get('ok') is True, f'parse_audio 失败（{name}）: {response.get("error")!r}')
            result = require_mapping(response.get('result'), f'parse_audio.result（{name}）')
            check_audio_result(result, name, generated[name], fields)
            print(
                f'PASS  parse_audio {name}: format={result["format"]} duration={result["duration"]} '
                f'has_cover={result["has_cover"]}'
            )

        for ext, fields in video_entries:
            name = f'sample{ext}'
            path = samples_dir / name
            expect(path.is_file(), f'能力表声明了视频扩展名 {ext}，样本目录缺少 {name}: {samples_dir}')
            expect(name in generated, f'样本 {name} 不在样本清单里（能力表声明了 {ext}）')
            response = client.request('probe_video', {'path': str(path)})
            expect(response.get('ok') is True, f'probe_video 失败（{name}）: {response.get("error")!r}')
            result = require_mapping(response.get('result'), f'probe_video.result（{name}）')
            check_video_result(result, name, generated[name], fields)
            print(
                f'PASS  probe_video {name}: format={result["format"]} duration={result["duration"]} '
                f'{result["width"]}x{result["height"]} codec={result["video_codec"]} '
                f'has_embedded_cover={result["has_embedded_cover"]}'
            )

        video_path = samples_dir / 'sample.mp4'
        expect(video_path.is_file(), f'抽帧样本 sample.mp4 不存在: {samples_dir}')
        for ext in cover_exts:
            name = f'sample{ext}'
            path = samples_dir / name
            expect(path.is_file(), f'能力表声明了内嵌封面扩展名 {ext}，样本目录缺少 {name}: {samples_dir}')
            expect(name in generated, f'样本 {name} 不在样本清单里（能力表声明了 {ext}）')
            response = client.request('extract_cover', {'path': str(path)})
            check_cover_response(response, name, generated=generated[name], png=png)
            print(f'PASS  extract_cover {name}')

        frame_params = {
            'path': str(video_path),
            'seeks': list(FRAME_SEEKS),
            'max_width': FRAME_MAX_WIDTH,
            'quality': 3,
        }
        response = client.request('extract_frame', frame_params)
        summary = check_frame_response(response, expect_frame=expect_frame, expect_no_decoder=expect_no_decoder)
        print(f'PASS  extract_frame: {summary}')

        # 并发：抽帧与解析同时发出，接收循环必须都能处理并回响应。
        frame_id = client.send('extract_frame', frame_params)
        parse_id = client.send('parse_audio', {'path': str(samples_dir / 'sample.mp3')})
        responses = client.collect([frame_id, parse_id])
        frame_summary = check_frame_response(
            responses[frame_id], expect_frame=expect_frame, expect_no_decoder=expect_no_decoder
        )
        parsed = responses[parse_id]
        expect(parsed.get('ok') is True, f'并发 parse_audio 失败: {parsed.get("error")!r}')
        print(f'PASS  concurrent: extract_frame(id={frame_id})={frame_summary}; parse_audio(id={parse_id}) ok')

        # 取消：目标在 cancel 到达前可能已完成，两种结果都接受；cancel 自身必须成功。
        target_id = client.send('parse_audio', {'path': str(samples_dir / 'sample.wav')})
        cancel_id = client.send('cancel', {'id': target_id})
        responses = client.collect([target_id, cancel_id])
        cancel_response = responses[cancel_id]
        expect(cancel_response.get('ok') is True, f'cancel 失败: {cancel_response!r}')
        expect(cancel_response.get('result') == {}, f'cancel.result 应为 {{}}: {cancel_response.get("result")!r}')
        target = responses[target_id]
        if target.get('ok') is True:
            target_summary = '已完成（ok）'
        else:
            error = require_mapping(target.get('error'), 'cancel 目标的 error')
            expect(error.get('code') == 'cancelled', f'被取消目标的 error.code 应为 cancelled: {error.get("code")!r}')
            target_summary = '已取消（cancelled）'
        missing_id = client.send('cancel', {'id': 1_000_000_000})
        missing_response = client.collect([missing_id])[missing_id]
        expect(missing_response.get('ok') is True, f'对不存在 id 的 cancel 应成功: {missing_response!r}')
        print(f'PASS  cancel: 目标{target_summary}；对已完成 / 不存在的 id 返回 ok')

        shutdown_id = client.send('shutdown')
        shutdown_response = client.collect([shutdown_id])[shutdown_id]
        expect(shutdown_response.get('ok') is True, f'shutdown 失败: {shutdown_response!r}')
        expect(shutdown_response.get('result') == {}, f'shutdown.result 应为 {{}}: {shutdown_response.get("result")!r}')
        code = client.wait_exit(SHUTDOWN_TIMEOUT)
        expect(code == 0, f'shutdown 后退出码应为 0，实际 {code}')
        print('PASS  shutdown: 应答 ok 后退出码 0')
    except SessionFailure as exc:
        tail = client.stderr_tail()
        if tail:
            raise SessionFailure(f'{exc}（内核 stderr 末尾：{tail}）') from exc
        raise
    finally:
        client.terminate()


# ---------------------------------------------------------------------------
# --app-url：壳侧 media_kernel_status 探针
# ---------------------------------------------------------------------------


def default_token_file() -> Path:
    """令牌文件缺省位置：`<CUBBY_HOME>/.config/auth_token.txt`；未设时按开发模式用仓库根。"""
    home = os.environ.get('CUBBY_HOME', '').strip()
    base = Path(home).expanduser() if home else PROJECT_ROOT
    return base / '.config' / 'auth_token.txt'


def wait_for_health(base_url: str, timeout: float = HEALTH_TIMEOUT) -> None:
    deadline = time.monotonic() + timeout
    last_error = '未请求'
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f'{base_url}/health', timeout=3) as response:
                if response.status == 200:
                    return
                last_error = f'HTTP {response.status}'
        except urllib.error.HTTPError as exc:
            last_error = f'HTTP {exc.code}'
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = str(exc)
        time.sleep(0.5)
    raise EnvironmentProblem(f'{base_url}/health 未在 {timeout:.0f}s 内就绪：{last_error}')


def run_app_smoke(
    app_url: str,
    token_file: Path,
    *,
    expect_no_video_decoder: bool = False,
) -> None:
    if not token_file.is_file():
        raise EnvironmentProblem(f'令牌文件不存在: {token_file}（用 --token-file 指定，或设置 CUBBY_HOME）')
    token = token_file.read_text(encoding='utf-8').strip()
    if not token:
        raise EnvironmentProblem(f'令牌文件为空: {token_file}')
    base_url = app_url.rstrip('/')
    if not base_url.startswith(('http://', 'https://')):
        raise EnvironmentProblem(f'--app-url 需要 http(s) 地址: {app_url!r}')
    wait_for_health(base_url)
    body = json.dumps({'kwargs': {'probe': True}}).encode('utf-8')
    request = urllib.request.Request(
        f'{base_url}/api/media-player__media_kernel_status',
        data=body,
        method='POST',
        headers={'Content-Type': 'application/json', 'X-Cubby-Token': token},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            text = response.read().decode('utf-8')
    except urllib.error.HTTPError as exc:
        raise SessionFailure(f'media_kernel_status 返回 HTTP {exc.code}') from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SessionFailure(f'media_kernel_status 调用失败: {exc}') from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SessionFailure(f'media_kernel_status 响应不是合法 JSON: {exc}') from exc
    envelope = require_mapping(payload, 'media_kernel_status 响应')
    result = require_mapping(envelope.get('result'), 'media_kernel_status.result')
    state = require_str(result.get('state'), 'media_kernel_status.result.state')
    print(f'PASS  app: /health 就绪，media_kernel_status.result.state = {state}')
    expect(
        state == 'ready',
        f'media_kernel_status.result.state = {state!r}，期望 ready（确认 CUBBY_NATIVE_KERNEL 指向刚构建的内核，且内核未处于冷却 / 关闭）',
    )
    capabilities = require_mapping(result.get('capabilities'), 'media_kernel_status.result.capabilities')
    parsers = require_mapping(capabilities.get('parsers'), 'media_kernel_status.result.capabilities.parsers')
    audio = require_list(parsers.get('audio'), 'media_kernel_status.result.capabilities.parsers.audio')
    expect(
        len(audio) > 0,
        'media_kernel_status.result.capabilities.parsers.audio 为空（产物内核没有声明任何音频解析器）',
    )
    decoders = require_mapping(capabilities.get('decoders'), 'media_kernel_status.result.capabilities.decoders')
    video_frame = require_list(
        decoders.get('video_frame'),
        'media_kernel_status.result.capabilities.decoders.video_frame',
    )
    if expect_no_video_decoder:
        expect(
            video_frame == [],
            f'--app-expect-no-video-decoder 要求 decoders.video_frame 为空: {video_frame!r}',
        )
    print(
        f'PASS  app: capabilities.parsers.audio = {len(audio)} 项，'
        f'decoders.video_frame = {len(video_frame)} 项'
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def resolve_binary(value: str) -> Path:
    raw = Path(value).expanduser()
    if raw.is_absolute():
        if raw.is_file():
            return raw.resolve()
        raise EnvironmentProblem(f'内核二进制不存在: {raw}')
    for base in (PROJECT_ROOT, Path.cwd()):
        candidate = base / raw
        if candidate.is_file():
            return candidate.resolve()
    raise EnvironmentProblem(f'内核二进制不存在: {PROJECT_ROOT / raw}（相对路径先按仓库根、再按当前目录解析）')


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='用真实 cubby-kernel 二进制跑协议会话与样本断言；可选用 --app-url 调用壳的 media_kernel_status 诊断 API'
    )
    parser.add_argument('--bin', help='内核二进制路径；相对路径先按仓库根、再按当前目录解析；只做 --app-url 探针时可省略')
    parser.add_argument(
        '--samples',
        help='样本目录；不存在或缺少同名样本时生成合成样本，已有同名文件直接使用',
    )
    parser.add_argument(
        '--no-generate',
        action='store_true',
        help='不生成任何样本：目录里必须已有全部 17 个 sample.* 同名文件（真实/外部样本只校验字段形状）',
    )
    expect_group = parser.add_mutually_exclusive_group()
    expect_group.add_argument('--expect-frame', action='store_true',
                              help='断言 extract_frame 抽帧成功（需真实可解码的 sample.mp4；Windows 用这个）')
    expect_group.add_argument(
        '--expect-no-decoder',
        action='store_true',
        help='断言 extract_frame 返回 decoder_unavailable 且 decoders.video_frame 为空（仅无解码器平台；Windows 不适用）',
    )
    parser.add_argument(
        '--app-url',
        help='壳的基地址（如 http://127.0.0.1:59401）；等 /health 后调用 media_kernel_status，断言 state=ready 与 parsers.audio 非空，不启动壳',
    )
    parser.add_argument(
        '--app-expect-no-video-decoder',
        action='store_true',
        help='与 --app-url 同用：断言应用的 capabilities.decoders.video_frame 为空（Linux debian:12 容器用）',
    )
    parser.add_argument(
        '--token-file',
        help='X-Cubby-Token 来源文件；缺省 <CUBBY_HOME>/.config/auth_token.txt（未设 CUBBY_HOME 时用仓库根）',
    )
    args = parser.parse_args(argv)
    if not args.bin and not args.app_url:
        parser.error('至少需要 --bin（协议会话）或 --app-url（应用侧探针）')
    if not args.bin and (args.samples or args.no_generate or args.expect_frame or args.expect_no_decoder):
        parser.error('--samples / --no-generate / --expect-frame / --expect-no-decoder 只能与 --bin 一起使用')
    if args.app_expect_no_video_decoder and not args.app_url:
        parser.error('--app-expect-no-video-decoder 只能与 --app-url 一起使用')
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.bin:
            binary = resolve_binary(args.bin)
            samples_dir, generated = prepare_samples(args.samples, bool(args.no_generate))
            run_protocol_session(
                binary,
                samples_dir,
                generated,
                expect_frame=bool(args.expect_frame),
                expect_no_decoder=bool(args.expect_no_decoder),
            )
        if args.app_url:
            token_file = Path(args.token_file).expanduser() if args.token_file else default_token_file()
            run_app_smoke(
                args.app_url,
                token_file,
                expect_no_video_decoder=bool(args.app_expect_no_video_decoder),
            )
    except EnvironmentProblem as exc:
        print(f'FAIL  {exc}', file=sys.stderr)
        return 2
    except SessionFailure as exc:
        print(f'FAIL  {exc}', file=sys.stderr)
        return 1
    print('PASS  kernel_session: 协议会话与样本断言全部通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
