# 目录索引（DirIndex）

目录树的事实（有哪些目录、各自的 mtime、各自的子目录）由 [shell/backend/dirs.py](../shell/backend/dirs.py) 的
`DirIndex` 统一持有，落在 `freshness.db` 里。插件不再各写一份目录快照。

本文写"现在的机制与边界"。为什么这么设计、当时量到的数字，写在 [shell/backend/dirs.py](../shell/backend/dirs.py)
与 [shell/backend/freshness.py](../shell/backend/freshness.py) 的 docstring 以及提交信息里。

## 为什么需要

目录的 `st_mtime` **只在它自己的直接子项被增删改名时前进，不向上传播**。往
`D:\图库\pixiv\<作者>\<作品>\` 里放一张图，只有 `<作品>` 那一层的 mtime 变化，`<作者>` 通常不变，
图库根更不会变。

旧实现把"能不能复用落盘快照"交给「根 mtime 未变 + 距上次走盘不超过 `dirs_ttl`」。根 mtime 证明
不到深层，于是只能靠 TTL 到期就重走全树；而重走发生在 HTTP 请求线程里（`list_albums` 的调用链）。
本机 10278 个目录：旧实现的走盘在热缓存下 11.7–12.1 s（其中约 8–9 s 花在每个目录的
`os.path.realpath` 上；同机只枚举 + `stat` 约 4 s），冷盘日志里出现过 107.6 s，这段时间界面上只有
一个 `await`。

现在改成：目录事实落 `freshness.db`，**核对只 `stat`**（10278 个目录约 0.6–1.4 s），**只有 mtime
变化的目录才 `scandir`**，并且整段核对跑在后台任务或普通 `sync` 里，不再挡首屏。

## 职责分层

| 层 | 归谁 | 内容 |
| --- | --- | --- |
| 目录事实 | `DirIndex`（跨插件共享） | 有哪些目录、各自的 mtime、各自直接子目录的名字 |
| 文件条目 | `FreshnessEngine` 的收集段 | 每个纳入索引的文件 `(mtime, size)`，写 `entries` 表 |
| 业务派生 | 各插件自己 | image-viewer 的相册树、封面、更新单元数 |
| 何时重算 | `FreshnessEngine` | 去抖、单飞、预算、`verify_cursor` 续跑 |

**插件不构造 `DirIndex`。** 它由 `FreshnessEngine` 持有，插件只经三个委托访问：`snapshot()`、
`mark_stale()`、`invalidate(paths)`。运行时的导入方向只有 `freshness.py` → `dirs.py`；`dirs.py`
不 import `freshness.py` 的运行时符号（类型注解走 `TYPE_CHECKING`），避免环。

## 数据面

一个插件一个库：`<cache_dir>/freshness.db`。

| 表 | 内容 |
| --- | --- |
| `dirs` | 目录键、`dir_mtime`、`file_count`、`size_sum`、`max_mtime`、`version`、`prefix` |
| `dir_children` | `(parent_key, name)` 两列：某个目录的直接子目录名 |
| `entries` | 某个目录里纳入索引的文件名与 `(mtime, size)` |
| `meta` | 标量：`dir_index_version`、`key_layout`、`content_version`、`verify_cursor`、`walked_at`、`roots`、`last_sync_at`、`last_verify_at` |

三个版本号分工固定，混用会让"升 schema"被当成"解析规则变了"，触发全库重算：

- `meta.dir_index_version`：目录事实的 schema 版本；
- `meta.key_layout`：条目键怎么拼（前缀 + 根内相对路径）；
- `meta.content_version`：解析规则（封面挑选、单元分组）的版本，由插件的 `freshness_spec` 声明。

`meta.dir_index_version` 与当前版本不符，或其余需要重建的情形（旧库缺这个键但只剩 `entries`
行、目录表为空）时**整份清空重建**：同一事务清 `dir_children`、`dirs`、`entries`、
`meta.content_version`、`meta.verify_cursor`，保留 `meta.key_layout`，下一次 `sync` 走一次
`walk_full()`。存量库（缺 marker 且 `dirs` 有行）不重建：从既有目录键就地反推 `dir_children`
并写 marker，`entries` 原样保留；根前缀未知时跳过反推、下一趟重试。版本不符的真 schema
变化不做旧缓存的原地迁移。

## 三段流程

| 段 | 方法 | 磁盘操作 | 产物 |
| --- | --- | --- | --- |
| 核对 | `DirIndex.verify` | 每个目录一次 `stat` | `changed` / `vanished` / `unreachable_roots` / `cursor` |
| 展开 | `DirIndex.expand` | 只对变化目录与新增子树 `scandir` | `new_dirs` / `vanished_dirs` / `files` / `namespaces` |
| 收集 | 引擎的 `_collect` | 无：只比对、写库 | `added` / `changed` / `removed` / `restamped` |

- **核对不读目录内容**：实现里不出现 `os.scandir` / `os.listdir` / `Path.iterdir`，也不 `stat` 文件。
- **`scandir` 只在展开与全树枚举两处**：`DirIndex.expand` 与 `walk_full()` 共用 `_scan`，不另
  写第三套遍历；展开把每个目录里纳入索引的文件的 `(name, mtime, size)` 一并交回
  （`ExpandReport.files`），`(mtime, size)` 取自同一次 `DirEntry.stat()`，收集段不再二次 `stat`。
- **展开的入参是引擎算出的目录键集合**：`sync` 给"核对报出的变化目录 + `restamp_targets` +
  库里缺少行的当前根顶层键"，手动校验给"快照里的全部目录"。`DirIndex` 不判断"该扫哪些目录"。
- **首次运行只有一遍**：`walk_full()` 返回 `{snapshot, files, unreachable_roots}`，收集段直接用
  `files` 落 `entries` 与 `dirs` 行，不再逐目录补扫。
- **预算**：`max_stat`（`DirIndex` 的构造参数，不进 `FreshnessSpec`）与 `max_dirs_per_sync`
  （变化目录数）分开计。核对预算用尽时报告 `complete=False` 与 `cursor`，下一趟从 `meta.verify_cursor`
  继续，走完清空。
- **手动校验（`audit`）走独立路径**：不经过核对的短路，把全部目录交给 `expand`，再逐条比对。
- **纯追加根走增量**：根集合只是在末尾追加新根、已有根前缀未变时，不调用 `walk_full()`：
  登记新根集合并核对旧根，新根的顶层键按“库里缺少行的当前根顶层键”交给 `expand` 展开。
  删根、换主根或前缀漂移仍需整份重建。

## 失效语义

保证的是**目录集合与文件集合的增删改名**，不保证文件内容变化。内容变化的权威结论只有两条路：
手动「校验」的逐项 `stat`，或按需读取时的 mtime/size 校验。

| 事件 | 能否发现 | 判据 |
| --- | --- | --- |
| 目录新增（任意深度） | 能 | 父目录 mtime 前进 → `verify.changed` → `expand.new_dirs` |
| 目录删除 / 改名 | 能 | 父目录 mtime 前进 → `expand.vanished_dirs`，整棵子树从 `dir_children` 递归删 |
| 文件新增 / 删除 / 改名 | 能 | 所在目录 mtime 前进 → 收集段的 `added` / `removed` |
| 同名文件原地替换（内容不同、长度相同） | **不能** | 目录 mtime 不变 |
| 删一个加一个、目录 mtime 恰好不变 | **不能** | 核对只看目录 mtime |
| 外部工具还原目录 mtime | **不能** | 同上 |
| 不可达根（拔盘、网络断开） | 不算删除 | `stat` 失败且 `Path.is_dir()` 为假 → 只进 `unreachable_roots` |
| 主根不可达 | 不写 `walked_at` | 否则界面会报"已核对"而实际一个目录都没核对 |
| 命名空间节点 `__<token>` | 能 | `stat` 它的物理根（额外根**顶层**的增删只改那块盘根的 mtime），但不计入 `statted` |

## 平台事实

- **目录 mtime 精确比较**（`==`）。旧实现的 0.5 s 容差会把"刚变过"当成"没变"，已随 `size_sum`
  一起退役；`ThumbCache._mtime_tolerance` 是另一件事，不受影响。
- **Windows 上 `DirEntry.stat()` 给出的目录 mtime 会滞后 `Path.stat()` 1–3 ms**。因此子目录的
  mtime 必须现 `stat`，只有文件可以用 `DirEntry.stat()`（零额外系统调用）。改回 `DirEntry.stat()`
  取目录时间，会让每次核对都把每个目录判成"变了"。
- POSIX 的目录 mtime 语义同构，但本项目只在 Windows/NTFS 上实测过。

## 边界

- **不做变更通知**：USN Journal 与常驻 `ReadDirectoryChangesW` 都没有实现。卷句柄通常需要管理员
  权限、日志会被覆盖，而且进程退出期间的变更仍然需要一次核对兜底。
- **不并行**：`verify` / `expand` 单线程。机械盘上并发 `stat` 是寻道竞争，插件里的 `scan_workers`
  只用于图像解码与尺寸读取。
- **不迁旧缓存**：版本不符即整份清空重建，见上面的数据面。

## 升级与首次安装

`list_albums`（image-viewer）不依赖目录索引是否已有数据，按可信度依次回退：

| # | 状态 | 判据 | 返回 |
| --- | --- | --- | --- |
| 1 | 快照可信 | `snapshot()` 非 None 且 `walked_at > 0` | 正常结果，`stale` 为假 |
| 2 | 快照陈旧 | `snapshot()` 非 None、`walked_at == 0` | 用旧目录集合建树，`stale` 为真 |
| 3 | 目录索引为空、落盘相册索引有条目 | `snapshot()` 为 None，但 `albums_index.json` 有条目 | 用条目集合成目录集合建树，`stale` 为真、`warming` 为假 |
| 4 | 真·首次安装 | 目录索引与相册条目都没有 | `warming` 为真，内容页显示"正在建立相册索引…" |

升级路径（`dir_index_version` 抬高、`freshness.db` 被清空）走状态 3：旧条目立即出图，**不出现
加载态**。只有状态 4 会让内容页渲染加载态——空态"暂无相册"会被读成数据丢了。

## 相关

- [docs/plugin-backend-layout.md](plugin-backend-layout.md)：插件后端的组件分层与迁移配方。
- [shell/backend/AGENTS.md](../shell/backend/AGENTS.md)：`shell/backend` 的模块地图。
- [plugins/image-viewer/AGENTS.md](../plugins/image-viewer/AGENTS.md)：本索引的消费方。
