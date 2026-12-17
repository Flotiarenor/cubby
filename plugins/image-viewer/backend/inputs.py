"""入口读取宿主配置的两段纯函数。

拆出原因：入口行数有硬上限，而这两段只做"从启动预设 / 依赖插件读一个值"的纯读取。
它们不持有状态、不碰磁盘、不访问插件实例，用例可以直接用字典与替身依赖验证。
"""

from typing import Any, Dict, Optional


def manga_root(preset: Any, dependency: Any) -> Optional[str]:
    """漫画根（来自漫画阅读插件 `manga-library` 的设置）；读不到时返回 None。

    时间线按这根画出的边界把"一本书"合并成一张卡，因此它属于跨插件联动而不是本插件
    的设置项：漫画插件不在、未配置或根目录不在本插件的图片根里时返回 None，调用方
    退化成普通图片，不会用文件名去猜。`_resolved_config` 的 `manga_root` 预设供自检
    与用例在不起插件的情况下指定同一根。
    """
    if isinstance(preset, dict) and preset.get('manga_root'):
        return str(preset['manga_root'])
    if dependency is None:
        return None
    try:
        settings = dependency.get_settings()
    except Exception:
        return None
    root = settings.get('root_dir') if isinstance(settings, dict) else None
    return str(root) if root else None


def raw_settings(preset: Any, stored: Any) -> Dict[str, Any]:
    """启动时预设 ∪ 当前设置文件（未脱敏、不含 schema 默认值，不能用 setting() 代替）。"""
    data: Dict[str, Any] = {}
    if isinstance(preset, dict):
        data.update(preset)
    if isinstance(stored, dict):
        data.update(stored)
    return data
