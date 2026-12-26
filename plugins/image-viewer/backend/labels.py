"""目录显示名映射：物理目录保持原名，只改变相册树/列表/标题的展示标签。

状态自持：标签字典与落盘（`cache_dir/dir_labels.json`）。键是 image-viewer 的虚拟相对
路径（与相册条目的 `path` 相同：第一根不带前缀，额外根带 `__<命名空间>`，空串代表根），
值只用于展示。映射由附属插件经宿主 API `apply_directory_labels` 整份推送，本插件不读
其它插件的数据库，也不扫描图片来猜作者。

目录改名时同一次调用里的 `renames` 会把已保存的相册可见性配置（收纳 / 提升 / 展开 /
保留可见）与标签键一起迁到新路径；物理路径、缩略图键与文件查找完全不变。
"""

import logging
from typing import Any, Callable, Dict, Optional

from shell.backend.json_cache import read_json, write_json

log = logging.getLogger(__name__)


def _norm_key(value: Any) -> str:
    """虚拟相对路径归一成相册条目的写法：反斜杠 → 正斜杠，去首尾斜杠。"""
    return str(value or '').replace('\\', '/').strip('/')


def _clean_labels(labels: Any) -> Dict[str, str]:
    """只收非空展示名；空值按「没有映射」处理，调用方回退物理目录名。"""
    out: Dict[str, str] = {}
    if not isinstance(labels, dict):
        return out
    for key, value in labels.items():
        path = _norm_key(key)
        text = str(value if value is not None else '').strip()
        if text:
            out[path] = text
    return out


def _rename_pairs(renames: Any) -> Dict[str, str]:
    """把 `{旧路径: 新路径}` 或 `[(旧, 新), ...]` 归一成非空映射。"""
    pairs: Dict[str, str] = {}
    items = renames.items() if isinstance(renames, dict) else (renames or [])
    for old, new in items:
        old_key, new_key = _norm_key(old), _norm_key(new)
        if not old_key or not new_key or old_key == new_key:
            continue
        pairs[old_key] = new_key
    return pairs


def _remap_path(path: str, pairs: Dict[str, str]) -> str:
    """把路径（含它的下级）按最长的旧前缀改到新路径；不匹配时原样返回。"""
    best_old = ''
    for old in pairs:
        if (path == old or path.startswith(f'{old}/')) and len(old) > len(best_old):
            best_old = old
    if not best_old:
        return path
    return pairs[best_old] + path[len(best_old):]


def _remap_labels(labels: Dict[str, str], pairs: Dict[str, str]) -> Dict[str, str]:
    """迁到新路径；键碰撞时保留原路径未被改名的那个键已有的值。

    两次遍历是刻意的：先把原样保留的键全部落位，再填迁入的键（`setdefault`），
    这样碰撞结果与字典迭代顺序无关；同一新键被多个旧键迁入时也只取排序最小的
    那个旧键，避免落盘顺序影响展示名。
    """
    if not pairs:
        return dict(labels)
    out: Dict[str, str] = {}
    moved: Dict[str, str] = {}
    for key in sorted(labels):
        value = labels[key]
        new_key = _remap_path(key, pairs)
        if new_key == key:
            out[new_key] = value
        elif new_key not in moved:
            moved[new_key] = value
    for new_key in sorted(moved):
        out.setdefault(new_key, moved[new_key])
    return out


class DirectoryLabels:
    """目录显示名映射与路径改名时的标签键迁移。"""

    def __init__(self, paths: Any, album_config: Any,
                 on_changed: Callable[[bool], None]) -> None:
        self._paths = paths
        self._config = album_config
        self._on_changed = on_changed
        self._labels: Dict[str, str] = self._load()

    # ===== 落盘 =====

    def _load(self) -> Dict[str, str]:
        return _clean_labels(read_json(self._paths.dir_labels_file, default=None))

    def _save(self, labels: Dict[str, str]) -> bool:
        """把给定映射原子落盘；失败只记日志并返回 False，内存态由调用方决定是否更新。"""
        if not write_json(self._paths.dir_labels_file, labels, indent=2,
                          create_parent=True):
            log.error('[ImageViewer] 保存目录显示名映射失败: %s',
                      self._paths.dir_labels_file)
            return False
        return True

    def rebind(self) -> None:
        """换根后重读新根缓存目录里的映射（由入口在根变更时调用）。"""
        self._labels = self._load()

    # ===== 读取 =====

    def get(self) -> Dict[str, str]:
        """当前映射（拷贝，供宿主 API 与测试读取）。"""
        return dict(self._labels)

    def label_for(self, rel_path: str, fallback: str = '') -> str:
        """该虚拟目录的展示标签；没有映射或值为空时返回调用方给的物理回退值。"""
        return self._labels.get(_norm_key(rel_path)) or fallback

    # ===== 写入 / 迁移 =====

    def apply(self, labels: Optional[Dict[str, str]] = None,
              renames: Any = None) -> Dict[str, Any]:
        """整份替换显示名映射，并把路径改名迁移到新位置。

        `labels` 必须是 `{虚拟路径: 展示名}` 字典或 `None`（缺省表示只迁移已有映射
        的键）；非字典的入参整份拒绝，不动现有映射也不迁移配置。`renames` 是目录
        改名对，配置与标签键同步迁移。只有映射/配置真的变了才失效相册索引与列表
        缓存；目录改名（`renames` 非空）额外把目录事实标脏。映射落盘失败时内存态与
        磁盘保持一致（保留旧映射），返回 `success: False` 与 `error`。
        """
        if labels is not None and not isinstance(labels, dict):
            return {
                'success': False,
                'error': '目录显示名映射必须是 {路径: 显示名} 字典',
                'count': len(self._labels),
                'labels_changed': False,
                'config_changed': False,
                'renames': 0,
            }
        pairs = _rename_pairs(renames)
        if labels is None:
            next_labels = _remap_labels(self._labels, pairs)
        else:
            next_labels = _remap_labels(_clean_labels(labels), pairs)
        labels_changed = next_labels != self._labels
        labels_error = ''
        if labels_changed:
            if self._save(next_labels):
                self._labels = next_labels
            else:
                # 落盘失败：不把内存态改成磁盘上没有的那份，下一次写成功时再一起对齐
                labels_error = '保存目录显示名映射失败'
                labels_changed = False
                next_labels = dict(self._labels)
        config_changed = bool(self._config.migrate_paths(pairs)) if pairs else False
        if labels_changed or config_changed or pairs:
            self._on_changed(not pairs)
        result: Dict[str, Any] = {
            'success': not labels_error,
            'count': len(next_labels),
            'labels_changed': labels_changed,
            'config_changed': config_changed,
            'renames': len(pairs),
        }
        if labels_error:
            result['error'] = labels_error
        return result
