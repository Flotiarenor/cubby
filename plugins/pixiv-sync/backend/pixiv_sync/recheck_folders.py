"""重校验后的画师目录校正：只处理本地 source_state=available 的作品。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from . import artist as artist_mod

log = logging.getLogger(__name__)


def _top_dir(path: Path, root: Path) -> str:
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return ""
    return parts[0] if len(parts) > 1 else ""


def reconcile_available_folders(
    root: Path,
    artists_file: Path,
    works: Dict[int, Dict[str, Any]],
    local: Dict[int, List[Path]],
    invalidate_host: Optional[Callable[[str], None]] = None,
    on_rename: Optional[Callable[[str, str], None]] = None,
    authors: Optional[Dict[Any, Any]] = None,
) -> int:
    """按当前作者名校正目录；归属/目标/空名有歧义时跳过。

    当前作者名与显示名映射同一口径：`authors` 表（`{uid: {name, state}}`）的
    `authors.name` 优先、`works.user_name` 回退。目录归属歧义只按 uid 判 ——
    同一 uid 的作品历史上留下了不同 `user_name` 不构成歧义。

    成功改名的目录会按 `(旧目录名, 新目录名)` 回调 `on_rename`（回调抛错只记
    warning，不影响其余目录与返回结果），供调用方把宿主的显示名映射与相册配置
    迁移到新路径。
    """
    author_names: Dict[int, str] = {}
    for key, info in (authors or {}).items():
        try:
            uid_key = int(key)
        except (TypeError, ValueError):
            continue
        if isinstance(info, dict):
            name = str(info.get("name") or "").strip()
        else:
            name = str(info or "").strip()
        if uid_key and name:
            author_names[uid_key] = name

    candidates: Dict[str, Tuple[int, str]] = {}
    for iid, row in works.items():
        if str(row.get("source_state") or "") != "available":
            continue
        try:
            uid = int(row.get("user_id") or 0)
        except (TypeError, ValueError):
            continue
        uname = author_names.get(uid) or str(row.get("user_name") or "").strip()
        paths = local.get(iid) or []
        folder = _top_dir(paths[0], root) if paths else ""
        if not folder or uid <= 0 or not uname:
            continue
        existing = candidates.get(folder)
        if existing is None:
            candidates[folder] = (uid, uname)
        elif existing[0] != uid:
            # 同一目录出现多个作者 id 才是归属不明；同一 uid 的旧名字不参与判歧义
            candidates[folder] = (0, "")
    if not candidates:
        return 0

    owners: Dict[str, Set[int]] = {}
    unresolved: Set[str] = set()
    for iid, paths in local.items():
        row = works.get(iid) or {}
        try:
            uid = int(row.get("user_id") or 0)
        except (TypeError, ValueError):
            uid = 0
        for path in paths:
            folder = _top_dir(path, root)
            if not folder:
                continue
            if uid:
                owners.setdefault(folder, set()).add(uid)
            else:
                unresolved.add(folder)

    by_uid: Dict[int, List[str]] = {}
    for folder, (uid, _name) in candidates.items():
        by_uid.setdefault(int(uid), []).append(folder)

    cache = artist_mod.load_cache(artists_file)
    renamed = 0
    changed = False
    for folder, (uid, uname) in candidates.items():
        if uid <= 0 or not str(uname).strip() or not folder:
            continue
        if len(by_uid.get(uid, [])) != 1:
            continue
        if folder in unresolved or owners.get(folder) != {uid}:
            continue
        old_dir = root / folder
        if not old_dir.is_dir():
            continue
        target_name = artist_mod.sanitize(uname)
        if target_name == "unknown":
            continue
        if target_name == folder:
            if cache.get(str(uid)) != folder:
                cache[str(uid)] = folder
                changed = True
            continue
        target_dir = root / target_name
        if target_dir.exists() or any(
            key != str(uid) and value == target_name for key, value in cache.items()
        ):
            continue
        try:
            old_dir.rename(target_dir)
        except OSError as exc:
            log.warning("[pixiv-sync] 重校验迁移画师目录失败 %s: %s", folder, exc)
            continue
        cache[str(uid)] = target_name
        changed = True
        renamed += 1
        if on_rename is not None:
            try:
                on_rename(folder, target_name)
            except Exception as exc:
                log.warning("[pixiv-sync] 改名回调失败 %s → %s: %s",
                            folder, target_name, exc)

    if changed:
        try:
            artist_mod.save_cache(artists_file, cache)
        except Exception as exc:      # 缓存写失败只记 warning，不打断已完成的改名
            log.warning("[pixiv-sync] 保存画师目录缓存失败: %s", exc)
    if renamed and invalidate_host is not None:
        try:
            invalidate_host("pixiv-sync:recheck-rename")
        except Exception as exc:      # 通知图库是尽力而为，不改写重校验结果
            log.warning("[pixiv-sync] 通知宿主画师目录变化失败: %s", exc)
    return renamed
