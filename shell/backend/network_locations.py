"""本地目录 → 网络位置来源的元数据登记（壳级共享）。

「网络位置」的产物仍然是一个普通本地绝对目录（所有消费方的后端只认本地路径），
但来源信息（团体 / 用户 / 共享目录 / 可选下级目录）需要跟着这个本地目录走：
保存设置、重启应用、重新打开任何使用 `FolderPicker` 的设置页时，目录行都要显示
为「网络位置」，而不是回落成一个普通的额外目录。

为什么不放 localStorage：壳偏好已经因为 WebView2 的 LevelDB 截断问题搬到了服务端
（见 shell_prefs.py）；来源信息是用户可感知的设置状态，同样必须由服务端落盘。

为什么不塞进各插件自己的设置：`FolderPicker` 是壳共享组件，同一份本地目录可能
同时出现在图片相册、媒体播放器、漫画中心等插件的目录列表里；把元数据放在壳配置
目录的独立文件里，所有宿主共享同一份来源信息，插件后端不需要新增字段。

存储形状（`<config_dir>/network_locations.json`）::

    {"locations": [
        {
            "localPath": "D:\\\\network-demo",
            "provider": "group-mesh",
            "providerLabel": "团体组网",
            "segments": [
                {"label": "团体", "value": "harness"},
                {"label": "用户", "value": "owner"},
                {"label": "共享目录", "value": "photos"},
                {"label": "下级目录", "value": "相册"}
            ]
        }
    ]}

`segments` 只做展示，不参与路径解析；来源信息损坏或超限时整条丢弃，不影响其它目录。
"""

from __future__ import annotations

import copy
import os
from typing import Any, Dict, List, Optional

from shell.backend.settings_store import SettingsStore

#: 存储名（决定 `<config_dir>/<name>.json`）；保留名，不与插件目录同名。
STORE_NAME = 'network_locations'
#: 最多登记的本地目录条目数：只防畸形数据让配置无限增长。
MAX_LOCATIONS = 500
#: 每条来源最多几段；当前 group-mesh 为 团体 / 用户 / 共享目录 / 下级目录。
MAX_SEGMENTS = 8
_MAX_LOCAL_PATH = 1024
_MAX_PROVIDER = 64
_MAX_PROVIDER_LABEL = 128
_MAX_SEGMENT_LABEL = 64
_MAX_SEGMENT_VALUE = 512


def _clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ''
    text = ''.join(ch for ch in value.strip() if ch >= ' ' and ch != '\x7f')
    return text[:limit]


def normalize_local_path(value: Any) -> str:
    """规范化本地目录：去首尾空白，去掉末尾多余分隔符（盘符根与 `/` 保留）。"""
    text = _clean_text(value, _MAX_LOCAL_PATH)
    if not text:
        return ''
    if text in ('/', '\\'):
        return text
    if len(text) >= 2 and text[1] == ':' and all(ch in '\\/' for ch in text[2:]):
        return text[:2] + text[2:3]
    stripped = text.rstrip('\\/')
    return stripped or text[0]


def _key_for(local_path: str) -> str:
    """去重键：与 `FolderPicker.normalize` 同一口径；Windows 盘符路径大小写不敏感。"""
    text = normalize_local_path(local_path)
    if len(text) >= 2 and text[1] == ':':
        return os.path.normcase(text).replace('\\', '/').lower()
    return text


def _normalize_segments(raw: Any) -> List[Dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, str]] = []
    for item in raw[:MAX_SEGMENTS]:
        if not isinstance(item, dict):
            continue
        value = _clean_text(item.get('value'), _MAX_SEGMENT_VALUE)
        if not value:
            continue
        label = _clean_text(item.get('label'), _MAX_SEGMENT_LABEL)
        out.append({'label': label, 'value': value})
    return out


def _normalize_entry(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    local_path = normalize_local_path(raw.get('localPath'))
    if not local_path:
        return None
    provider = _clean_text(raw.get('provider'), _MAX_PROVIDER)
    provider_label = _clean_text(raw.get('providerLabel'), _MAX_PROVIDER_LABEL)
    segments = _normalize_segments(raw.get('segments'))
    if not segments:
        return None
    return {
        'localPath': local_path,
        'provider': provider,
        'providerLabel': provider_label,
        'segments': segments,
    }


def normalize_locations(raw: Any) -> List[Dict[str, Any]]:
    """清洗整份列表：非法条目丢弃、按本地路径去重（后写覆盖前写）、限制条数。"""
    if not isinstance(raw, list):
        return []
    merged: Dict[str, Dict[str, Any]] = {}
    for item in raw:
        entry = _normalize_entry(item)
        if entry is None:
            continue
        merged[_key_for(str(entry['localPath']))] = entry
    entries = list(merged.values())
    if len(entries) > MAX_LOCATIONS:
        entries = entries[-MAX_LOCATIONS:]
    return entries


class NetworkLocationStore:
    """壳级网络位置来源登记；读 / 写都走 `SettingsStore` 的原子落盘与文件锁。"""

    def __init__(self, config_dir: str) -> None:
        self._store = SettingsStore(config_dir)

    def read(self) -> List[Dict[str, Any]]:
        data = self._store.get(STORE_NAME)
        raw = data.get('locations') if isinstance(data, dict) else None
        return normalize_locations(raw)

    def set_locations(self, locations: Any = None) -> Dict[str, Any]:
        if not isinstance(locations, list):
            return {'success': False, 'error': '网络位置列表必须是数组'}
        cleaned = normalize_locations(locations)
        try:
            self._store.set(STORE_NAME, {'locations': copy.deepcopy(cleaned)})
        except Exception as exc:
            return {'success': False, 'error': f'网络位置来源保存失败: {exc}'}
        return {'success': True, 'locations': cleaned}
