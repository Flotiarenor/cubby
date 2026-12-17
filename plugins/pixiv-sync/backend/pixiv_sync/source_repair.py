"""来源 URL 规范化：识别 Pixiv 占位地址，避免把空元数据当成可用来源。"""

from __future__ import annotations

from typing import Any, List

PLACEHOLDER_URL_MARKERS = ("limit_unknown_360",)


def normalize_urls(urls: Any) -> List[str]:
    """把来源 URL 归一为字符串列表。

    `None` 与其它非序列类型按空列表处理；单个字符串按一个 URL 处理，避免被
    逐字符迭代误判；序列里跳过空值与 `None`，其余元素转成字符串。
    """
    if urls is None:
        return []
    if isinstance(urls, str):
        return [urls] if urls.strip() else []
    if isinstance(urls, (list, tuple, set)):
        out: List[str] = []
        for item in urls:
            if item is None:
                continue
            text = str(item)
            if text.strip():
                out.append(text)
        return out
    return []


def is_placeholder_url(url: Any) -> bool:
    text = str(url or "")
    return any(marker in text for marker in PLACEHOLDER_URL_MARKERS)


def has_usable_urls(urls: Any) -> bool:
    return any(not is_placeholder_url(url) for url in normalize_urls(urls))
