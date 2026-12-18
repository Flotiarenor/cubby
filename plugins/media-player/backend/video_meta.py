"""视频时长探测：原生内核优先；无可用内核或无法解析时返回 None。

S8 起不再有 mutagen 回退：内核路径在适配器里先做路径形态检查（非绝对路径、不存在
或无法无损编码为 UTF-8 时不调用内核），再按能力表声明调用 `probe_video`；内核成功取
`duration`（`null` 或非数值记 None），其余情况一律返回 None。索引时长记为 0，播放时
前端 `<video>` 的 loadedmetadata 提供真实时长（UI 进度条即用），扫描流程不受影响。
"""

from __future__ import annotations

from typing import Any, Optional

#: 内核适配组件：入口 `load_sibling` 注入；未注入时没有内核路径，返回 None。
_kernel_adapter: Any = None


def configure(kernel_adapter: Any) -> None:
    """注入内核适配组件（由入口调用）。"""
    global _kernel_adapter
    _kernel_adapter = kernel_adapter


def probe_duration(file_path: str) -> Optional[float]:
    """返回视频时长（秒）；无法解析或内核不可用时返回 None（播放时前端补真实时长）。"""
    adapter = _kernel_adapter
    if adapter is None:
        return None
    return adapter.video_probe(file_path)
