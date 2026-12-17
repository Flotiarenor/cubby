"""本地页文件布局：扩展名互认、旧根页归一与旧 GIF 清理。

GIF 下载后会被转成 .webp，同一页因此可能以 .gif 或 .webp 存在；下载去重、
补齐缺页与 GIF 批量必须按「同一页」判断是否存在，不能只认 URL 上的扩展名。
旧版单页作品曾以根文件 `{id}.ext` 保存，多页化时归一到 `{id}/{id}_p0.ext`。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, List, Optional
from urllib.parse import urlparse

log = logging.getLogger(__name__)

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp")


def as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def safe_ext(url: str) -> str:
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    return ext if ext in IMAGE_EXTS else ".jpg"


def page_files(target_dir: Path, stem: str) -> List[Path]:
    """同页的有效本地文件（GIF 转换后是 .webp，原文件是 .gif）。"""
    found: List[Path] = []
    for ext in IMAGE_EXTS:
        path = target_dir / f"{stem}{ext}"
        try:
            if path.is_file() and path.stat().st_size > 0:
                found.append(path)
        except OSError:
            continue
    return found


def has_page(target_dir: Path, stem: str) -> bool:
    return bool(page_files(target_dir, stem))


def same_content(left: Path, right: Path) -> bool:
    """两份图片是否逐字节相同；读不了按不同处理（宁可不删）。"""
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
        with left.open("rb") as fa, right.open("rb") as fb:
            while True:
                chunk = fa.read(65536)
                if chunk != fb.read(65536):
                    return False
                if not chunk:
                    return True
    except OSError:
        return False


def normalize_root_pages(sub: Path, iid: int) -> None:
    """多页作品补页前，把旧的 `{id}.ext` 归到 `{id}/{id}_p0.ext`。

    页文件夹已有有效第 0 页时，旧根文件是同一页的遗留副本：内容一致才删除，
    不一致保留并记 warning（不丢可能不同的旧图）。页 0 缺失或只有 0 字节残片时
    把根文件搬进文件夹（覆盖 0 字节残片）。
    """
    root_files: List[Path] = []
    for ext in IMAGE_EXTS:
        root_file = sub / f"{iid}{ext}"
        try:
            if root_file.is_file() and root_file.stat().st_size > 0:
                root_files.append(root_file)
        except OSError:
            continue
    if not root_files:
        return
    folder = sub / str(iid)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        log.warning(f"[pixiv-sync] 创建工作页文件夹失败 {folder}: {error}")
        return
    for root_file in root_files:
        valid_p0 = [
            p for p in (folder / f"{iid}_p0{ext}" for ext in IMAGE_EXTS)
            if p.is_file() and p.stat().st_size > 0
        ]
        if not valid_p0:
            dest = folder / f"{iid}_p0{root_file.suffix.lower()}"
            try:
                os.replace(root_file, dest)
            except OSError as error:
                log.warning(f"[pixiv-sync] 旧根文件归一失败 {root_file}: {error}")
            continue
        if any(same_content(root_file, page0) for page0 in valid_p0):
            try:
                root_file.unlink()
                log.info(f"[pixiv-sync] 清理与第 0 页重复的旧根文件 {root_file}")
            except OSError as error:
                log.warning(f"[pixiv-sync] 清理旧根文件失败 {root_file}: {error}")
        else:
            log.warning(
                f"[pixiv-sync] 作品 {iid} 的旧根文件 {root_file.name} 与页文件夹第 0 页"
                "内容不同，保留原文件"
            )


def remove_legacy_gif(sub: Path, iid: int) -> bool:
    legacy = sub / f"{iid}.gif"
    if not legacy.exists():
        return False
    try:
        legacy.unlink()
        return True
    except OSError as error:
        log.warning(f"[pixiv-sync] 删除旧 GIF 失败 {legacy}: {error}")
        return False
