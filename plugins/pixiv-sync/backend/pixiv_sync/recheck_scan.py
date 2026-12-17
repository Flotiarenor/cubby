"""重校验的本地盘点与作者归属辅助：扫描本地图片、识别占位图、从目录解析作者。"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, List, Set, Tuple

from . import store

PLACEHOLDER_SIZE = 18627
PLACEHOLDER_SHA256 = "470e3a595ffdfe2ad30ee8bbc7ade66d94d3771dc01cac0b4efaccdd25bcd5b2"


def is_placeholder(path: Path) -> bool:
    """体积与 SHA 同时命中才认定是 Pixiv 的 360 占位图，不误伤真图。"""
    try:
        if path.stat().st_size != PLACEHOLDER_SIZE:
            return False
        return hashlib.sha256(path.read_bytes()).hexdigest() == PLACEHOLDER_SHA256
    except OSError:
        return False


def scan_local(
    pixiv_root: Path,
    check_placeholder: Callable[[Path], bool] = is_placeholder,
) -> Tuple[Dict[int, List[Path]], Dict[int, Set[int]], Dict[int, List[Path]],
           Dict[int, List[Path]]]:
    """一次遍历得到 本地/页号/真图/占位图 四份索引；0 字节残片不算图片。"""
    local: Dict[int, List[Path]] = {}
    real_paths: Dict[int, List[Path]] = {}
    placeholder_paths: Dict[int, List[Path]] = {}
    local_pages: Dict[int, Set[int]] = {}
    if not pixiv_root.exists():
        return local, local_pages, real_paths, placeholder_paths
    for current, dir_names, filenames in os.walk(pixiv_root):
        dir_names[:] = [d for d in dir_names if not d.startswith(".")]
        for name in filenames:
            match = store.ID_NAME_RE.match(name)
            if not match:
                continue
            iid = int(match.group(1))
            path = Path(current) / name
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size <= 0:
                # 与 store.scan_local 同口径：0 字节残片不算图片，交给「校验本地内容」清理。
                continue
            local.setdefault(iid, []).append(path)
            local_pages.setdefault(iid, set()).add(int(match.group(2) or 0))
            if check_placeholder(path):
                placeholder_paths.setdefault(iid, []).append(path)
            else:
                real_paths.setdefault(iid, []).append(path)
    return local, local_pages, real_paths, placeholder_paths


def artists_by_name(path: Path) -> Dict[str, int]:
    """读 artists.json（uid → 目录名），反向成 目录名 → uid 供 404 归属解析。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: Dict[str, int] = {}
    if isinstance(data, dict):
        for uid, name in data.items():
            try:
                uid_int = int(uid)
            except (TypeError, ValueError):
                continue
            text = str(name or "").strip()
            if text:
                out.setdefault(text, uid_int)
    return out


def dir_authors(local: Dict[int, List[Path]], works: Dict[int, Dict[str, Any]],
                pixiv_root: Path) -> Dict[str, Counter]:
    """统计每个一级目录里的 (user_id, user_name) 作品数，用于 404 归属多数决。"""
    by_dir: Dict[str, Counter] = {}
    for iid, paths in local.items():
        row = works.get(iid)
        if not row or not row.get("user_id") or not paths:
            continue
        directory = top_dir(paths[0], pixiv_root)
        if directory:
            by_dir.setdefault(directory, Counter())[
                (int(row["user_id"]), row.get("user_name") or "")
            ] += 1
    return by_dir


def top_dir(path: Path, pixiv_root: Path) -> str:
    """图片所在的一级目录名；直接放在 pixiv 根下或不在根内时返回空串。"""
    try:
        parts = path.relative_to(pixiv_root).parts
    except ValueError:
        return ""
    return parts[0] if len(parts) > 1 else ""
