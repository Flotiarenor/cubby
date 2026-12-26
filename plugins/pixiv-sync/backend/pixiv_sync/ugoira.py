"""ugoira（动图）作品：下载 zip 帧序列并转换为动画 WebP 保存。

Pixiv 的 ugoira 作品：
  - illust.type == "ugoira"；
  - original_image_url 指向 **zip**（帧 PNG 序列，经 i.pximg.net CDN 提供）；
  - 每帧的播放时长（delay, 毫秒）**不在 zip 里**，需另调
    `pixiv_mini.PixivClient.ugoira_metadata()`（v1/ugoira/metadata）获取
    `frames: [{file, delay}, ...]` 与 `zip_urls.medium`。

本模块只负责「zip 字节 → 动画 WebP 文件」的转换，网络下载与任务编排
（去重/失败语义/限流）在 download.py 的 process_ugoira 中完成。

输出使用动画 WebP：画质好、体积小，浏览器 <img> 原生播放；image-viewer 扫描白名单已含
.webp，缩略图生成取首帧静态，无需改宿主。转换由进程内 Rust 图像库
（``shell.backend.image_native.ugoira_to_webp``）完成：按原帧顺序把帧写到系统临时目录的
普通文件，再交给 Rust 逐帧流式编码（丢 alpha、保留 RGB、q90、无限循环），不依赖 Pillow。
成功时经 ``shell.backend.atomic_write.atomic_write_bytes`` 写目标同目录唯一临时文件再
``os.replace``（保留已有目标权限、新文件按 umask）；任何失败抛 ``PixivError``，不写半截
目标并清理临时文件与临时目录。

防御上限（对网络 zip 的帧数/单文件/总像素做硬限制，避免内存被恶意或
异常文件打爆）：
  - MAX_FRAMES       单作品最多帧数
  - MAX_FILE_BYTES   解压出的单帧最大字节数
  - MAX_TOTAL_PIXELS 全部帧累计像素上限（通过 Rust 只读文件头尺寸累计校验）
超过上限一律抛 PixivError（调用方按“失败下次重试”处理，不会崩溃）。
"""

import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pixiv_mini import PixivError

# 元数据缺失 delay 时的默认帧时长（毫秒，约 10fps）
DEFAULT_DELAY_MS = 100
# WebP 有损质量（ugoira 多为线稿/扁平色，q90 视觉无损且体积可控）
WEBP_QUALITY = 90

MAX_FRAMES = 1000
MAX_FILE_BYTES = 64 * 1024 * 1024  # 单帧解压上限 64MB
MAX_TOTAL_PIXELS = 400_000_000  # 累计像素上限（约 1080p×190 帧），编码内存保护
ALLOWED_FRAME_SUFFIXES = ('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp')


def parse_metadata(meta: Any) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """从 ugoira_metadata 响应中提取 (zip_url, frames)。

    zip_url 兼容 zip_urls.medium（新）与 zip_url（旧）；frames 每项含
    file（zip 内帧文件名）与 delay（毫秒）。
    解析失败/为空时返回 (None, [])，由调用方报错。
    """
    try:
        inner = (meta or {}).get("ugoira_metadata") or {}
        frames = inner.get("frames") or []
        zip_urls = inner.get("zip_urls") or {}
        zip_url = zip_urls.get("medium") or inner.get("zip_url") or ""
        out: List[Dict[str, Any]] = []
        for f in frames:
            if not isinstance(f, dict):
                continue
            fname = str(f.get("file") or "").strip()
            if not fname:
                continue
            out.append({"file": fname, "delay": int(f.get("delay") or 0)})
        return (str(zip_url).strip() or None), out
    except Exception:
        return None, []


def _frame_suffix(name: str) -> str:
    """临时帧文件后缀：只允许受支持图像扩展名，其余规范化为 ``.png``。"""
    suffix = Path(name).suffix.lower()
    return suffix if suffix in ALLOWED_FRAME_SUFFIXES else '.png'


def convert(zip_path: Path, frames: List[Dict[str, Any]], out_path: Path) -> int:
    """把 ugoira zip 按 frames 顺序交 Rust 编码为动画 WebP 写入 out_path。

    返回成功写入的帧数。zip 缺失帧、超上限、Rust 库不可用或编码失败均抛 PixivError；
    目标先写同目录临时文件再原子替换，失败时不留下半截目标。
    """
    if not frames:
        raise PixivError("ugoira 帧清单为空，无法转换")
    if len(frames) > MAX_FRAMES:
        raise PixivError(f"ugoira 帧数 {len(frames)} 超过上限 {MAX_FRAMES}")
    frames_data: List[bytes] = []
    delays: List[int] = []
    frame_names: List[str] = []
    try:
        with zipfile.ZipFile(str(zip_path)) as zf:
            # zip 内文件名可能带目录；按 basename 建立映射便于按 frames[].file 取帧
            name_map: Dict[str, str] = {}
            for arc in zf.namelist():
                if arc.endswith("/"):
                    continue
                name_map.setdefault(arc.rsplit("/", 1)[-1], arc)

            for f in frames:
                fname = f["file"].rsplit("/", 1)[-1]
                arc = name_map.get(fname)
                if arc is None:
                    raise PixivError(f"ugoira 帧 {fname!r} 不在 zip 内")
                info = zf.getinfo(arc)
                if info.file_size > MAX_FILE_BYTES:
                    raise PixivError(
                        f"ugoira 帧 {fname} 体积 {info.file_size} 超上限 {MAX_FILE_BYTES}"
                    )
                data = zf.read(arc)
                if len(data) > MAX_FILE_BYTES:
                    raise PixivError(
                        f"ugoira 帧 {fname} 解压后体积 {len(data)} 超上限 {MAX_FILE_BYTES}"
                    )
                frames_data.append(data)
                frame_names.append(fname)
                delay = int(f.get("delay") or 0)
                delays.append(delay if delay > 0 else DEFAULT_DELAY_MS)

            if not frames_data:
                raise PixivError("ugoira zip 为空")
    except PixivError:
        raise
    except (zipfile.BadZipFile, FileNotFoundError, OSError) as e:
        raise PixivError(f"ugoira zip 损坏或不可读: {e}") from None
    except (KeyError, TypeError, ValueError) as e:
        raise PixivError(f"ugoira 帧清单格式错误: {e}") from None

    try:
        from shell.backend import image_native
        from shell.backend.atomic_write import atomic_write_bytes
    except ImportError as e:  # pragma: no cover - 随包始终存在
        raise PixivError("进程内 Rust 图像库不可用，无法转换 ugoira 动画") from e

    try:
        with tempfile.TemporaryDirectory(prefix="cubby-ugoira-") as tmp_dir:
            paths: List[Path] = []
            total_pixels = 0
            for index, data in enumerate(frames_data):
                frame_path = Path(tmp_dir) / (
                    f"frame-{index:05d}{_frame_suffix(frame_names[index])}"
                )
                try:
                    frame_path.write_bytes(data)
                except OSError as e:
                    raise PixivError(f"ugoira 帧写入临时目录失败: {e}") from None
                try:
                    width, height = image_native.dimensions(frame_path)
                except image_native.NativeImageError as exc:
                    raise PixivError(
                        f"ugoira 帧 {frame_names[index]!r} 图像头解析失败: "
                        f"{exc.status} ({exc.code})"
                    ) from None
                except image_native.NativeImageUnavailable as exc:
                    raise PixivError(f"ugoira 帧尺寸读取失败（Rust 图像库不可用）: {exc}") from None
                if width <= 0 or height <= 0:
                    raise PixivError(f"ugoira 帧 {frame_names[index]!r} 尺寸无效")
                total_pixels += width * height
                if total_pixels > MAX_TOTAL_PIXELS:
                    raise PixivError(
                        "ugoira 累计像素超上限"
                        f"（{total_pixels} > {MAX_TOTAL_PIXELS}），请拆分或忽略该动图"
                    )
                paths.append(frame_path)
            try:
                converted = image_native.ugoira_to_webp(
                    paths, delays, quality=float(WEBP_QUALITY), loop_count=0,
                )
            except image_native.NativeImageError as exc:
                raise PixivError(
                    f"ugoira 动画 WebP 编码失败: {exc.status} ({exc.code})，"
                    f"操作 {exc.operation}"
                ) from None
            except image_native.NativeImageUnavailable as exc:
                raise PixivError(f"ugoira 动画 WebP 编码失败（Rust 图像库不可用）: {exc}") from None
        if not converted.data:
            raise PixivError("动画 WebP 输出为空")
        atomic_write_bytes(out_path, converted.data)
    except PixivError:
        raise
    except Exception as e:
        raise PixivError(f"动画 WebP 编码失败: {e}") from None
    return len(frames_data)
