"""作者目录显示名映射：把 pixiv-sync 的当前作者名同步给宿主 image-viewer。

宿主把目录的展示标签（相册树 / 列表 / 标题）做成一份通用的 `{相对路径: 显示名}` 映射，
物理目录、缩略图键与文件查找仍按真实相对路径。pixiv-sync 拥有两份来源：

- `artists.json`：uid → 当前画师目录名（物理目录）；
- `works.db`：`authors.name`（优先）/ `works.user_name`（回退）→ 作者当前名。

本组件把两者合成 `{宿主虚拟路径: 作者当前名}` 整份推给宿主；作者名与目录名相同时不写
条目（让显示名回退到物理目录名，同时清掉旧映射）。插件不扫描图片、不读宿主的相册配置。

更新时机：插件加载（补齐已有映射）、同步 / 只刷新名单结束（作者改名与下载时目录迁移）、
来源重校验（作者补录与目录校正）、单张下载与信息补齐（作者名更新）。每次只在映射或
目录改名真的变化时才写宿主，宿主据此失效相册索引与列表缓存。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from . import artist as artist_mod

log = logging.getLogger(__name__)


def _norm_name(value: Any) -> str:
    return str(value if value is not None else "").strip().strip("/")


class DirectoryLabels:
    """从作者名与画师目录缓存算映射，并经宿主 API 写入 image-viewer。"""

    def __init__(self, paths, workspace, lock, host_getter: Callable[[], Any]) -> None:
        self._paths = paths
        self._workspace = workspace
        self._lock = lock
        self._host_getter = host_getter

    # ---------- 宿主路径 ----------

    @staticmethod
    def _base_key(host: Any, target: Path) -> Optional[str]:
        """`pixiv/` 根在宿主里的虚拟相对路径（第一根不加前缀，额外根带 `__<命名空间>`）。"""
        lister = getattr(host, "list_roots", None)
        if not callable(lister):
            return None
        try:
            roots = lister()
        except Exception as exc:
            log.warning("[pixiv-sync] 读取宿主根目录失败: %s", exc)
            return None
        if not isinstance(roots, list):
            return None
        try:
            target_real = Path(os.path.realpath(target))
        except OSError:
            target_real = target
        for entry in roots:
            if not isinstance(entry, dict) or not entry.get("path"):
                continue
            try:
                root_real = Path(os.path.realpath(str(entry["path"])))
                parts = target_real.relative_to(root_real).parts
            except (OSError, ValueError):
                continue
            prefix = _norm_name(entry.get("prefix") or "")
            pieces = [piece for piece in (prefix, *parts) if piece]
            return "/".join(pieces)
        return None

    @staticmethod
    def _key_for(base: str, dir_name: str) -> str:
        name = _norm_name(dir_name)
        return f"{base}/{name}" if base else name

    def _rename_keys(self, base: str,
                     renames: Optional[Iterable[Tuple[str, str]]]) -> Dict[str, str]:
        pairs: Dict[str, str] = {}
        for old, new in renames or []:
            old_name, new_name = _norm_name(old), _norm_name(new)
            if not old_name or not new_name or old_name == new_name:
                continue
            pairs[self._key_for(base, old_name)] = self._key_for(base, new_name)
        return pairs

    # ---------- 映射计算 ----------

    def _author_names(self) -> Optional[Dict[int, str]]:
        """`authors.name` 优先、`works.user_name` 回退的 uid → 当前作者名；读库失败返回 None。"""
        try:
            conn = self._workspace.db().conn()
            with self._lock:
                authors = {
                    int(uid): str(name or "").strip()
                    for uid, name in conn.execute("SELECT user_id, name FROM authors")
                    if uid
                }
                rows = conn.execute(
                    "SELECT user_id, user_name, COUNT(*) AS n FROM works"
                    " WHERE user_id > 0 AND TRIM(COALESCE(user_name, '')) <> ''"
                    " GROUP BY user_id, user_name ORDER BY user_id, n DESC, user_name"
                ).fetchall()
        except Exception as exc:
            log.warning("[pixiv-sync] 读取作者名失败: %s", exc)
            return None
        names: Dict[int, str] = {}
        for uid, user_name, _count in rows:
            try:
                key = int(uid)
            except (TypeError, ValueError):
                continue
            text = str(user_name or "").strip()
            if key and text and key not in names:
                names[key] = text
        for uid, name in authors.items():
            if name:
                names[uid] = name
        return names

    def mapping(self, host: Any, base: Optional[str] = None) -> Optional[Dict[str, str]]:
        """当前完整的 `{宿主虚拟路径: 作者当前名}`；宿主根或作者名读不到时返回 None。"""
        if base is None:
            base = self._base_key(host, self._paths.pixiv_root())
        if base is None:
            return None
        names = self._author_names()
        if names is None:
            return None
        artists = artist_mod.load_cache(self._paths.artists_file())
        labels: Dict[str, str] = {}
        for uid, dir_name in artists.items():
            try:
                uid_int = int(uid)
            except (TypeError, ValueError):
                continue
            folder = _norm_name(dir_name)
            display = names.get(uid_int) or ""
            if not folder or not display or display == folder:
                continue
            labels[self._key_for(base, folder)] = display
        return labels

    # ---------- 写入宿主 ----------

    def sync(self, renames: Optional[Iterable[Tuple[str, str]]] = None) -> Optional[Dict[str, Any]]:
        """把当前映射（含目录改名）推给宿主；宿主不可用或映射未变化时安全返回。"""
        try:
            host = self._host_getter()
        except Exception:
            return None
        if host is None:
            return None
        apply = getattr(host, "apply_directory_labels", None)
        if not callable(apply):
            return None
        base = self._base_key(host, self._paths.pixiv_root())
        if base is None:
            return None
        rename_pairs = self._rename_keys(base, renames)
        mapping = self.mapping(host, base)
        if mapping is None and not rename_pairs:
            return None
        getter = getattr(host, "get_directory_labels", None)
        current: Any = None
        if callable(getter):
            try:
                current = getter()
            except Exception:
                current = None
        if mapping is not None and not rename_pairs and current == mapping:
            return {"labels": len(mapping), "renames": 0, "applied": False}
        try:
            result = apply(mapping, rename_pairs or None)
        except Exception as exc:
            log.warning("[pixiv-sync] 写入宿主目录显示名失败: %s", exc)
            return None
        return {
            "labels": len(mapping) if mapping is not None else None,
            "renames": len(rename_pairs),
            "applied": True,
            "result": result,
        }
