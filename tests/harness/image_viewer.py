"""image-viewer 用例的共享夹具（不属于被测代码，也不被 unittest 直接收集）。

目录集合由壳的 `DirIndex` 持有，插件不再自己走全树：需要"索引已建立"的用例（相册树、
时间线、失效链路）都要先把索引铺好。这段逻辑原先在五个用例文件里各有一份，语义与失败
现象完全一致，所以收在这里一份。
"""

from __future__ import annotations


def seed_dir_index(plugin):
    """先把共享原语的目录索引建起来（插件不再自己走全树，首帧只会返回 warming）。

    一趟 `sync(force=True)` 就够：首次建立索引走 `walk_full`，它自己会把 `walked_at`
    盖成可信（`on_dirs_changed` 只丢相册索引、不再标脏目录事实），所以同步返回之后
    `list_albums` 就是 `stale=False` 的稳态。

    引擎不可用（`freshness_spec` 非法等）时原样返回：那种用例本来就不该依赖目录索引。
    设置相关的用例必须在**设置存储挂好之后**调用它，否则 pixiv 标记会按错误设置在索引里
    落定。
    """
    engine = plugin.freshness.engine()
    if engine is None:
        return plugin
    engine.spec.min_sync_interval = 0.0
    engine.sync('', force=True)
    return plugin
