"""目录索引性能基线探针（`bench_dir_index`，只读）。

为什么需要它：image-viewer 的启动等待不在渲染，而在"重启后要重新确认一棵 1 万目录的树
还在不在"。优化这一层的所有方案（stat-only 核对、后台核对、变更通道）都需要一把**同一
进程、同一机器、同一图库**的尺子来证明"改前 / 改后"确实变快了。单元测试用临时目录量不出
这个量级，只有真实图库能复现，所以这份脚本读真实图库、按项打印毫秒数，供基线表与回归门槛
复用。

Phase C 之后（目录事实迁到壳的 `shell/backend/dirs.py`）有三处口径变化，读数字前先看清：

* 插件**没有**自己的全树走盘入口了（`PathLayout.dirs_cache_file` 与 `DirSnapshot` 的枚举
  都已删除），所以 `walk` 项量的是"在这块盘上枚举整棵树要多久"（`os.walk` + 每目录一次
  `stat`，只枚举、不落库），**不再**包含旧实现里每目录两次 `os.path.realpath` 的开销。
  引擎的 `walk_full()` 会把结果写进 `freshness.db`，违反只读约束，因此本项不调用它。
* `stat` 的目录键来自**引擎快照**（`plugin.dirs_snapshot.view()`）：它就是"核对"要逐个
  `stat` 的那批目录。快照取不到时退回"条目集"（`plugin.entries.entries` 的键）；再取不到才
  递归枚举一次 `--root`，并在备注里标注"含 scandir、口径不同"。
* `albums-warm` 走引擎索引（期望 `stale=False`），`albums-entries` 走条目兜底（期望
  `stale=True`、`warming=False`）。两项都把 `stale` / `warming` / `changed` / `rescans`
  一起打印：判定不只看毫秒，还要看走的是哪条状态。

**只读保证（五条，缺一条就不成立）**

1. 插件落盘缓存的所有写入口在运行期被替换成"记账 + 丢弃"：`_albums.write_cached_json`
   （`albums_index.json`）、`_thumbs.write_json`（`image_meta.json`）、
   `_album_config.write_json`（`albums_config.json`）。替换发生在构造插件**之前**，因此连
   "启动时就写盘"这类路径也一并挡住；被挡下的每次调用只记进 `WriteGuard.attempts`。
2. 壳侧引擎数据面的四个写方法（`FreshnessStore.replace_dir` / `drop_dir` / `meta_set` /
   `clear`）在类上被替换：任何"核对 / 展开 / 置脏"试图写 `freshness.db` 都只被记录。
   本脚本不调用 `sync` / `verify` / `walk_full`，这条是兜底。
3. `ThumbCache._write` 在实例上被替换：任何"缩略图未命中、需要生成"的路径都只被记录，
   不会写进真实的 `thumbs.db`。
4. 跑完比对 `dirs_index.json` / `albums_index.json` / `image_meta.json` /
   `albums_config.json` / `thumbs.db` 的 `(size, mtime)`：任一变化且**本进程从未尝试写它**
   即判为"有绕过拦截的写路径"，以退出码 3 失败。其中 `dirs_index.json` 在 Phase C 之后
   **既不读也不写**，它恒应为"未变化"——把它留在清单里就是为了证明"没有谁又去碰那份死文件"。
   若某文件变了、而本进程对它的写**确实被拦过**，则记为"归属不明"并单独告警：运行中的
   Cubby 实例与本次测量共用同一个缓存目录，它写入同一文件是完全可能的，那种变化不能算到
   本次测量头上（但会让本次数字受干扰，所以报告里一并提示）。
5. 不碰正在运行的 Cubby 实例：不调它的 HTTP 接口、不写 `data/` 与 `.config/`
   （`.config/plugins/image-viewer.json` 只读，用来取 `root_dir` 与按目录设置）。

**`freshness.db` 为什么不进第 4 条的指纹清单**：它是引擎的数据面，运行中的 Cubby 实例随时会
写它，把它的 `(size, mtime)` 当判据只会得到与本次测量无关的失败。因此改用第 2 条的写方法
拦截来保证"本次测量没有写引擎库"。读路径（`FreshnessStore.connect()` 的 PRAGMA 与
`CREATE TABLE IF NOT EXISTS`）会打开库但不改数据，`-wal` / `-shm` 也可能被创建，这与插件
自身的每次请求行为一致。

**校准前置（本轮新增，两道信号）**

1. `init > INIT_BUDGET_MS`（600 ms）：构造插件要读十几 MB 缓存，机器 CPU / 顺序读被占满时
   它会明显变慢，此时任何数字都不可信。
2. **磁盘采样**：`init` 只做顺序读，抓不到**磁盘争用** —— 实测同一台机器上 `init` 稳定在
   271–363 ms，而同一次运行里的 `stat` 在 535 ms 与 1363 ms 之间跳（差别只在别的进程在抢
   磁头）。因此构造完插件后，在同一批目录上连量 `DISK_SAMPLE_ROUNDS`（2）轮、**取较小值**，
   与基线表记录的静默区间（0.047–0.059 ms/目录）比：超过 `1.6 × 0.059 ≈ 0.094` 判"磁盘忙"。
   两轮取小的理由：单轮常被"别人刚发起的读"染色（套件刚跑完、Defender 在扫时尤其明显）。

任一信号超预算：打印 `[无效测量] 机器忙` 并以退出码 4 结束，不产出可疑数字。**确实需要在
磁盘忙时取参考读数**，加 `--allow-busy`：此时输出首行标注 `[非门槛口径] 磁盘忙：…`、
结果末尾标"仅供参考"、退出码仍为 0 —— 但这组数字**不能写进门槛表**。

采样默认落在**图库卷**（只有和 `--root` 同一块盘，这个数字才能预测 `stat` / `walk` 会被拖
慢多少）。要用另一块盘做代理，传 `--calibrate-root <目录>`，并通常需要同步调整
`--calibrate-budget`（不同盘的静默基线本来就不同）。

**什么时候不该测**（完整说明见基线表的同名小节）：刚跑完会创建 / 删除上千目录的测试套件
之后的约两分钟窗口（Defender 在追着扫）、Defender 全盘扫描期间、运行中的 Cubby 实例正在
写同一份缓存时。这三种情况下 `stat` / `walk` / `thumbs` 会被成倍抬高，读数不是代码的问题。

为什么不把 cache 目录复制到临时目录：`thumbs.db` 约 3.6 GB，复制不可行；而引擎快照里的
路径指向真实图库，换了根就跑不出真实数字。所以用"写入口替换 + 事后校验"，比换目录更严格。

为什么不批量清系统文件缓存：需要管理员权限，且会干扰用户正在运行的应用。因此本表标注的
一律是"元数据缓存热"条件下的数字，冷盘不覆盖（真实冷盘记录见基线表）。

**各项含义**

- `init`：构造插件（读落盘索引、尺寸元数据并装配组件）。同时充当校准前置。
- `walk`：全树枚举（`os.walk` + 每目录一次 `stat`），进程内只跑一次；**只枚举、不落库**。
- `stat`：用引擎快照的目录键逐个 `stat`，**不 scandir**。这是"核对"的成本上界。
- `albums-warm`：引擎有目录事实 → 相册树重建（常态首屏，期望 `stale=False`）。
- `albums-entries`：引擎没有目录事实、落盘条目还在 → 由条目合成目录集合再建树
  （升级后的首屏，期望 `stale=True`、`warming=False`）。通过把引擎供给换成立即返回 `None`
  来进入这条状态，测完恢复。
- `albums-stale`：进程内条目全丢、目录事实还在 → 每个目录都要重扫（换排序设置 / 索引版本
  +1 的代价）。另起一个插件实例，避免污染其它项。
- `folder-items`：进相册页的混合列表（根目录），并给同进程第二遍的缓存命中数。
- `thumbs`：按 mtime 版本取封面缩略图字节的逐张成本（`/thumbs` 的后端部分）。
- `sqlite`：`thumbs.db` 的连接成本，分别给"裸连接"与"插件自己的连接（PRAGMA + DDL）"。

**为什么 `stat` 的门槛只认独占测法（上下文效应）**

同一个 `stat`（一万个目录、不 scandir）的实测量随上下文大幅波动：

- `--only stat`（新进程、它之前什么都没跑、整机空闲）：**约 0.54–0.56 s**；
- 全量运行里排在 `walk` 之后：**1.27–1.31 s**；磁盘被别的进程抢占时，单独跑也会到
  **1.36 s**（同一份代码、同一个目录集合）。

也就是说这个数字既受"之前跑过什么"影响，也受"此刻盘忙不忙"影响，两者都能把它抬到 2.4×。
门槛只认可比口径 —— **`stat` 一律用 `--only stat` 单独跑**（新进程、独占），并且必须通过
两道校准（`init ≤ 600 ms`、磁盘采样两轮取小 ≤ 0.094 ms/目录）。`thumbs` 同理（独占
150–174 ms / 全量 165–284 ms），因此它不设硬门槛。`albums-entries` 也受影响（静默冷首跑
110–145 ms，忙时 152–244 ms），所以它同样要求"静默机 + 新进程 + `--only albums-entries`"。

用法：

    venv/Scripts/python.exe tools/debug/bench_dir_index.py                    # 全部项
    venv/Scripts/python.exe tools/debug/bench_dir_index.py --only stat,walk   # 只跑指定项
    venv/Scripts/python.exe tools/debug/bench_dir_index.py --root D:\\图库      # 指定图库
    venv/Scripts/python.exe tools/debug/bench_dir_index.py --json out.json    # 存基线
    ... --allow-busy                          # 磁盘忙也出数（标"仅供参考"，不能当门槛）
    ... --calibrate-root C:\\Windows\\System32  # 换一块盘做校准采样（阈值通常也要换）
    ... --calibrate-budget 0.15                # 自定义判忙阈值（ms/目录，两轮取小）

退出码：`0` 全部完成且只读校验通过（含 `--allow-busy` 的参考读数）、`1` 运行异常、
`2` 参数 / 图库不可用、`3` 只读校验失败（缓存文件被写）、
`4` 校准未通过（`init` 超预算或磁盘采样超阈值 = 机器忙，本次数字作废）。

实测记录与噪声说明见交付的基线表；本脚本只负责"同一口径重复量"。
"""

import argparse
import importlib.util
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_MAIN = PROJECT_ROOT / 'plugins' / 'image-viewer' / 'backend' / 'main.py'
CONFIG_FILE = PROJECT_ROOT / '.config' / 'plugins' / 'image-viewer.json'

#: 校准前置：`init` 超过这个毫秒数就判定"机器忙"，本次测量作废（见头部说明）
INIT_BUDGET_MS = 600.0

#: 校准第二道信号（磁盘争用，`init` 抓不到）：抽 `DISK_SAMPLE_SIZE` 个目录逐个 `stat`，
#: **同一批目录连量 `DISK_SAMPLE_ROUNDS` 轮取较小值**（第一轮常撞上别人刚发起的读），
#: 再与基线表记录的静默区间比：超过 `1.6 × QUIET_BASELINE_MAX_MS`（≈0.094）判"磁盘忙"。
#: 实测静默 0.047–0.059 ms/目录；被抢磁头时 0.12–0.28（套件刚跑完、Defender 扫描）。
DISK_SAMPLE_SIZE = 200
DISK_SAMPLE_ROUNDS = 2
QUIET_BASELINE_MAX_MS = 0.059
DISK_SAMPLE_BUDGET_MS = round(1.6 * QUIET_BASELINE_MAX_MS, 3)

#: 可单独执行的项（`init` 是其余项的前置，总会被执行一次）
ITEMS: Tuple[str, ...] = (
    'init', 'walk', 'stat', 'albums-warm', 'albums-entries', 'albums-stale',
    'folder-items', 'thumbs', 'sqlite',
)

#: 只读校验盯住的文件（文件名 → 校验基准由 `PathLayout.cache_dir` 拼出来）
WATCHED_CACHE_FILES: Tuple[str, ...] = (
    'dirs_index.json', 'albums_index.json', 'image_meta.json', 'albums_config.json', 'thumbs.db',
)

#: 引擎数据面的写方法（类级拦截，见头部只读保证第 2 条）
ENGINE_WRITE_METHODS: Tuple[str, ...] = ('replace_dir', 'drop_dir', 'meta_set', 'clear')


def _force_utf8() -> None:
    """控制台按 UTF-8 输出：图库路径与目录名含中文，Windows 默认 GBK 会直接抛错。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


def emit(text: str = '') -> None:
    sys.stdout.write(text + '\n')


def ms_since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


def load_plugin_module() -> Any:
    """按插件管理器的方式载入后端入口（不起壳、不注册 API）。"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    spec = importlib.util.spec_from_file_location('iv_bench_dir_index', str(PLUGIN_MAIN))
    if spec is None or spec.loader is None:
        raise RuntimeError(f'无法加载插件入口: {PLUGIN_MAIN}')
    module: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_local_settings(settings_path: Path) -> Dict[str, Any]:
    """本地插件设置（只读）：取 `root_dir` 与按目录设置。

    为什么从本地配置读而不是把图库路径写死：真实图库路径属于开发机私有信息，仓库里的
    示例路径约定用 `D:\\…` 占位，`tools/check_private_paths.py` 也会拦下被复制进
    受跟踪文件的本地真实路径。因此在开发机上"不带参数运行"等价于"用当前配置的图库"。
    """
    try:
        data = json.loads(settings_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class WriteGuard:
    """把落盘写入口换成"记账 + 丢弃"，并在最后校验缓存文件确实没变。"""

    def __init__(self, module: Any) -> None:
        self._module = module
        self._patched: List[Tuple[Any, str, Any]] = []
        #: 被挡下的写调用（标签 = 目标文件名），用于证明"该写的路径被走到了、但没落盘"
        self.attempts: List[str] = []
        self._before: Dict[str, Tuple[int, float]] = {}

    # ----- 安装 -----

    def install_module_patches(self) -> None:
        """替换插件兄弟模块里的落盘函数（发生在构造插件之前）。"""
        targets = (
            ('_albums', 'write_cached_json', 'albums_index.json'),
            ('_thumbs', 'write_json', 'image_meta.json'),
            ('_album_config', 'write_json', 'albums_config.json'),
        )
        for module_name, attr, label in targets:
            owner = getattr(self._module, module_name, None)
            if owner is None or not callable(getattr(owner, attr, None)):
                continue
            self._patched.append((owner, attr, getattr(owner, attr)))
            setattr(owner, attr, self._blocker(label))

    def install_engine_patches(self) -> None:
        """类级拦截引擎数据面的写方法：本次测量不会写 `freshness.db`。"""
        try:
            from shell.backend.freshness import FreshnessStore
        except Exception:
            return
        for attr in ENGINE_WRITE_METHODS:
            original = getattr(FreshnessStore, attr, None)
            if not callable(original):
                continue
            self._patched.append((FreshnessStore, attr, original))
            setattr(FreshnessStore, attr, self._blocker('freshness.db'))

    def install_instance_patches(self, plugin: Any) -> None:
        """替换缩略图库的写方法：未命中需要生成时不写真实 `thumbs.db`。"""
        cache = getattr(getattr(plugin, 'thumbs', None), 'cache', None)
        if cache is None or not callable(getattr(cache, '_write', None)):
            return
        self._patched.append((cache, '_write', cache._write))
        cache._write = self._blocker('thumbs.db')

    def _blocker(self, label: str) -> Any:
        def blocked(*_args: Any, **_kwargs: Any) -> bool:
            self.attempts.append(label)
            return True            # 调用方按"写成功"处理，于是不会刷 error 日志、也不会重试
        return blocked

    # ----- 校验 -----

    @staticmethod
    def cache_paths(plugin: Any) -> List[Path]:
        cache_dir = plugin.paths.cache_dir
        return [cache_dir / name for name in WATCHED_CACHE_FILES]

    @staticmethod
    def _fingerprint(paths: List[Path]) -> Dict[str, Tuple[int, float]]:
        stamp: Dict[str, Tuple[int, float]] = {}
        for path in paths:
            try:
                stat = path.stat()
            except OSError:
                stamp[str(path)] = (-1, -1.0)
                continue
            stamp[str(path)] = (stat.st_size, stat.st_mtime)
        return stamp

    def snapshot(self, plugin: Any) -> None:
        self._before = self._fingerprint(self.cache_paths(plugin))

    def verify(self, plugin: Any) -> Dict[str, str]:
        """比对缓存文件；返回 {文件名: 'bypass' | 'ambiguous'}。

        `bypass` 表示文件变了、而本进程从未尝试写它 —— 说明存在一条没被替换掉的写路径，
        这是探针自身的缺陷，必须失败。`ambiguous` 表示文件变了、但本进程对它的写确实被
        拦过：同一缓存目录还被运行中的实例使用，无法归因（见头部只读保证第 4 条）。
        """
        after = self._fingerprint(self.cache_paths(plugin))
        result: Dict[str, str] = {}
        for path, value in after.items():
            if self._before.get(path) == value:
                continue
            name = Path(path).name
            result[name] = 'ambiguous' if self.attempts.count(name) else 'bypass'
        return result


def make_plugin(module: Any, root: str, settings: Dict[str, Any]) -> Any:
    """构造插件实例：绕过 SettingsStore，把本地设置注入为启动预设（与单测同一手法）。"""
    config: Dict[str, Any] = dict(settings)
    config['root_dir'] = root
    config.setdefault('dirs_prewarm', False)     # 预热会把走盘挪到后台，量不到真实首屏
    module.ImageViewerPlugin._resolved_config = config
    return module.ImageViewerPlugin({'name': 'image-viewer'},
                                    {'directories': {'data_root': root}})


def album_facts(result: Dict[str, Any], rescans: Any) -> str:
    """相册树的四个状态口径：判定时和毫秒一起看（见头部"三项口径变化"）。"""
    return (f'stale={bool(result.get("stale"))} warming={bool(result.get("warming"))} '
            f'changed={result.get("changed")} rescans={rescans}')


class Bench:
    """一次探针运行的全部状态：模块、插件、写守卫、目录键来源。"""

    def __init__(self, root: str, settings: Dict[str, Any], settings_path: Path) -> None:
        self.root = root
        self.settings = settings
        self.settings_path = settings_path
        self.module = load_plugin_module()
        self.guard = WriteGuard(self.module)
        self.guard.install_module_patches()
        self.guard.install_engine_patches()
        self.plugin: Any = None
        self.init_ms = 0.0
        self.dirs: Optional[Dict[str, float]] = None   # 缓存住目录键 → mtime，供多项复用
        self._walked = False
        #: 磁盘采样（校准第二道信号）：每轮的平均毫秒/目录，以及两轮取小后的判定值
        self.disk_sample_ms = 0.0
        self.disk_sample_dirs = 0
        self.disk_sample_rounds: List[float] = []
        self.calibrate_root: Optional[Path] = None
        self.calibrate_budget = DISK_SAMPLE_BUDGET_MS
        #: 门槛口径是否成立（`albums-warm` 要求 stale=False；`albums-entries` 要求
        #: stale=True 且 warming=False）。判定不只看毫秒，见头部"三项口径变化"。
        self.gate_flags: Dict[str, bool] = {}

    # ----- 前置 -----

    def build(self, calibrate_root: Optional[Path] = None,
              calibrate_budget: float = DISK_SAMPLE_BUDGET_MS) -> None:
        started = time.perf_counter()
        self.plugin = make_plugin(self.module, self.root, self.settings)
        self.init_ms = ms_since(started)
        self.guard.install_instance_patches(self.plugin)
        self.guard.snapshot(self.plugin)
        self.measure_disk_sample(calibrate_root, calibrate_budget)

    def _calibration_paths(self, calibrate_root: Optional[Path]) -> List[Path]:
        """校准采样的目录清单。

        默认抽**图库卷**（引擎快照里的目录，均匀取样）——只有和 `--root` 同一块盘，
        这个数字才能预测 `stat` / `walk` 会被拖慢多少。`--calibrate-root` 允许换一块盘
        采样（例如套件刚把图库盘折腾过），但那时判忙阈值要跟着换（`--calibrate-budget`），
        因为不同盘的静默基线本来就不同。
        """
        if calibrate_root is not None:
            picked: List[Path] = [calibrate_root]
            for _depth in range(2):                   # 根下两层足够凑满 200 个目录
                for base in list(picked):
                    if len(picked) >= DISK_SAMPLE_SIZE:
                        break
                    try:
                        with os.scandir(base) as entries:
                            for entry in entries:
                                if len(picked) >= DISK_SAMPLE_SIZE:
                                    break
                                try:
                                    if entry.is_dir():
                                        picked.append(Path(entry.path))
                                except OSError:
                                    continue
                    except OSError:
                        continue
                if len(picked) >= DISK_SAMPLE_SIZE:
                    break
            return picked[:DISK_SAMPLE_SIZE]
        try:
            view = self.plugin.dirs_snapshot.view()
        except Exception:
            view = None
        keys = list(view or self.plugin.entries.entries)
        if not keys:
            return []
        keys.sort()
        step = max(1, len(keys) // DISK_SAMPLE_SIZE)
        picked = []
        for rel in keys[::step][:DISK_SAMPLE_SIZE]:
            physical, _inner = self.plugin.paths.resolve_dir(str(rel))
            if physical is not None:
                picked.append(physical)
        return picked

    def measure_disk_sample(self, calibrate_root: Optional[Path] = None,
                            calibrate_budget: float = DISK_SAMPLE_BUDGET_MS) -> None:
        """抽一批目录逐个 stat，量"此刻这块盘有多忙"（校准第二道信号）。

        为什么不能只看 `init`：`init` 是十几 MB 的顺序读 + JSON 解析，别的进程抢磁头时它几乎
        不变；而 `stat` / `walk` 是成千上万次随机元数据查找，会被成倍抬高。用一个小的采样
        直接量这一点，比事后看某个门槛项更早、也更便宜。

        **两轮取较小值**：单轮容易被"别人刚发起的读"染色（套件刚跑完、Defender 在扫时尤其
        明显）；取小值近似"这块盘现在最快能给到多少"，也就是这次测量不会被拖到多慢。
        """
        self.calibrate_root = calibrate_root
        self.calibrate_budget = calibrate_budget
        picked = self._calibration_paths(calibrate_root)
        if not picked:
            return
        rounds: List[float] = []
        for _ in range(DISK_SAMPLE_ROUNDS):
            started = time.perf_counter()
            for path in picked:
                try:
                    path.stat()
                except OSError:
                    pass
            rounds.append(round(ms_since(started) / len(picked), 4))
        self.disk_sample_dirs = len(picked)
        self.disk_sample_rounds = rounds
        self.disk_sample_ms = min(rounds)

    def disk_sample_note(self) -> str:
        if not self.disk_sample_dirs:
            return '磁盘采样: 不可用（没有可采样的目录）'
        rounds = ' / '.join(f'{value:.4f}' for value in self.disk_sample_rounds)
        source = f'校准根 {self.calibrate_root}' if self.calibrate_root else '图库卷'
        verdict = '静默' if self.disk_sample_ms <= self.calibrate_budget else '偏慢'
        return (f'磁盘采样: {self.disk_sample_dirs} 个目录（{source}），'
                f'{DISK_SAMPLE_ROUNDS} 轮 {rounds} → 取小 {self.disk_sample_ms:.4f} ms/目录'
                f'（预算 ≤ {self.calibrate_budget:.3f} = 1.6× 静默上界 '
                f'{QUIET_BASELINE_MAX_MS:.3f}）→ {verdict}')

    def dir_facts(self) -> Dict[str, Any]:
        """插件诊断里的目录事实字段；旧版本缺字段时给安全默认（不直接下标）。"""
        try:
            report = self.plugin.diagnose()
        except Exception as exc:
            return {'diagnose_error': f'{type(exc).__name__}: {exc}'}
        return {
            'dirs_cache_entries': report.get('dirs_cache_entries'),
            'dirs_snapshot_usable': report.get('dirs_snapshot_usable'),
            'dirs_snapshot_stale': report.get('dirs_snapshot_stale'),
            'dirs_snapshot_absent': report.get('dirs_snapshot_absent'),
            'dirs_walked_at': report.get('dirs_walked_at'),
            'dir_index_last_pass': report.get('dir_index_last_pass'),
        }

    def dirs_source(self) -> Tuple[Dict[str, float], str]:
        """目录键的来源：引擎快照 → walk 结果 → 条目集 → 递归枚举。

        返回 (目录键 → mtime, 来源说明)。**引擎快照优先**：它就是"核对"要逐个 `stat`
        的那批目录；其余来源的成本差别很大，来源说明必须进备注（第三种起含 scandir）。
        """
        view = None
        try:
            view = self.plugin.dirs_snapshot.view()      # 引擎内部已缓存，重复调用很便宜
        except Exception:
            view = None
        if view:
            return dict(view), f'引擎快照（{len(view)} 个目录）'
        if self.dirs:
            return self.dirs, f'walk 结果（{len(self.dirs)} 个目录）'
        entries = self.plugin.entries.entries
        if entries:
            return ({str(key): float(record.get('mtime') or 0.0)
                     for key, record in entries.items() if isinstance(record, dict)},
                    f'条目集（{len(entries)} 个目录）')
        enumerated = self.enumerate_tree()
        self.dirs = enumerated
        return enumerated, f'递归枚举（{len(enumerated)} 个目录，含 scandir、口径不同）'

    def enumerate_tree(self) -> Dict[str, float]:
        """只枚举不落库的全树枚举：`os.walk` + 每目录一次 `stat`。"""
        found: Dict[str, float] = {}
        root = Path(self.root)
        for current, dir_names, _files in os.walk(root):
            dir_names[:] = [name for name in dir_names
                            if not name.startswith('.') and name != '.cache']
            path = Path(current)
            if path == root:
                continue
            try:
                found[str(path.relative_to(root).as_posix())] = path.stat().st_mtime
            except OSError:
                continue
        return found

    def entries(self) -> Dict[str, Any]:
        return self.plugin.entries.entries

    def album_rescans(self) -> Any:
        try:
            return self.plugin.albums.diagnostics().get('last_build_scans')
        except Exception:
            return '?'

    # ----- 各项 -----

    def run(self, name: str) -> Tuple[float, str]:
        return getattr(self, '_item_' + name.replace('-', '_'))()

    def _item_init(self) -> Tuple[float, str]:
        return self.init_ms, '读落盘索引 / 尺寸元数据并装配组件；同时是校准前置'

    def _item_walk(self) -> Tuple[float, str]:
        if self._walked:
            raise RuntimeError('walk 同一进程只允许跑一次（本项很贵且会掩盖真实冷盘差异）')
        self._walked = True
        started = time.perf_counter()
        dirs = self.enumerate_tree()
        elapsed = ms_since(started)
        self.dirs = dirs
        return elapsed, (f'{len(dirs)} 个目录；os.walk + 每目录一次 stat，'
                         f'只枚举不落库、不含 realpath（Phase C 后插件已无走盘入口）；'
                         f'元数据缓存热')

    def _item_stat(self) -> Tuple[float, str]:
        """按引擎快照的目录键逐个 stat（不 scandir）：核对层的成本上界。"""
        dirs, source = self.dirs_source()
        targets: List[Path] = []
        missing = 0
        for rel in dirs:
            physical, _inner = self.plugin.paths.resolve_dir(rel)
            if physical is None:
                missing += 1
                continue
            targets.append(physical)
        started = time.perf_counter()
        failures = 0
        for path in targets:
            try:
                path.stat()
            except OSError:
                failures += 1
        elapsed = ms_since(started)
        per = round(elapsed / len(targets), 4) if targets else 0.0
        return elapsed, (f'{len(targets)} 个目录（缺失 {missing} / 失败 {failures}），'
                         f'平均 {per} ms/目录，不含 scandir；来源 {source}')

    def _item_albums_warm(self) -> Tuple[float, str]:
        """引擎有目录事实 → 相册树重建（期望 `stale=False`）。"""
        engine_ms = 0.0
        if getattr(self.plugin, '_freshness_engine', None) is None:
            started = time.perf_counter()
            try:
                self.plugin.dirs_snapshot.view()      # 触发引擎建连与快照装载
            except Exception:
                pass
            engine_ms = ms_since(started)
        try:
            stale_now = bool(self.plugin.dirs_snapshot.stale())
        except Exception:
            stale_now = True
        if stale_now:
            # 引擎处于 stale：首屏会退化成"整树重扫"（实测 25 s 量级），那是 `albums-stale`
            # 的语义。这里不测，既不让每次提交变成 25 s，也不把慢路径的数字冒充门槛。
            self.gate_flags['albums-warm'] = False
            note = ('[非门槛口径] 引擎 stale（walked_at=0）：首屏会退化成整树重扫，'
                    '本项未测量；等引擎完成一次核对（运行中的实例会后台做完）后重跑')
            if engine_ms:
                note += f'；引擎首次就绪 {engine_ms} ms'
            return 0.0, note
        self.plugin.albums._cached = None
        self.plugin.albums._cached_at = 0.0
        started = time.perf_counter()
        result = self.plugin.albums.list_albums()
        elapsed = ms_since(started)
        self.gate_flags['albums-warm'] = (not result.get('stale')
                                          and not result.get('warming'))
        note = (f'{len(result.get("albums") or [])} 个相册，{album_facts(result, self.album_rescans())}；'
                f'落盘写回被拦 {self.guard.attempts.count("albums_index.json")} 次（未落盘）')
        if engine_ms:
            note += f'；引擎首次就绪 {engine_ms} ms（已单列，不计入本项）'
        return elapsed, note

    def _item_albums_entries(self) -> Tuple[float, str]:
        """引擎没有目录事实、落盘条目还在 → 由条目合成目录集合（期望 stale=True, warming=False）。

        做法：把引擎供给换成立即返回 `None`，清掉相册 TTL 缓存后重跑真实入口
        `list_albums`，测完恢复。这样量的就是产品路径（含 `_dirs_from_entries` 合成），
        而不是绕过入口直接调 builder。
        """
        snapshot = self.plugin.dirs_snapshot
        original = snapshot._engine_provider
        entries = len(self.entries())
        snapshot._engine_provider = lambda: None
        self.plugin.albums._cached = None
        self.plugin.albums._cached_at = 0.0
        self.dirs = None                      # 引擎视图被挡住，缓存也不能复用
        try:
            started = time.perf_counter()
            result = self.plugin.albums.list_albums()
            elapsed = ms_since(started)
        finally:
            snapshot._engine_provider = original
            self.dirs = None
        note = (f'{len(result.get("albums") or [])} 个相册（条目 {entries}），'
                f'{album_facts(result, self.album_rescans())}；'
                f'落盘写回被拦 {self.guard.attempts.count("albums_index.json")} 次（未落盘）')
        self.gate_flags['albums-entries'] = (bool(result.get('stale'))
                                             and not result.get('warming'))
        stages: Dict[str, Any] = {}
        try:
            stages = self.plugin.albums.diagnostics().get('list_albums_stages_ms') or {}
        except Exception:
            stages = {}
        if 'dirs_snapshot' in stages:
            note += f'；dirs_snapshot={stages.get("dirs_snapshot")} ms'
        return elapsed, note

    def _item_albums_stale(self) -> Tuple[float, str]:
        """目录事实还在、进程内条目全丢 → 每个目录都要重扫（换设置 / 版本 +1 的代价）。

        另行构造插件实例：本项会改内存里的条目表，跑在主实例上会污染后续各项。
        重扫结果按正常路径会落盘，但写入口已被替换，因此不会碰真实 `albums_index.json`。
        """
        stale = make_plugin(self.module, self.root, self.settings)
        self.guard.install_instance_patches(stale)
        stale.entries.clear()
        stale.albums._cached = None
        stale.albums._cached_at = 0.0
        started = time.perf_counter()
        result = stale.albums.list_albums()
        elapsed = ms_since(started)
        rescans = '?'
        try:
            rescans = stale.albums.diagnostics().get('last_build_scans')
        except Exception:
            pass
        return elapsed, (f'另起实例；{len(result.get("albums") or [])} 个相册，'
                         f'stale={bool(result.get("stale"))} warming={bool(result.get("warming"))} '
                         f'changed={result.get("changed")} rescans={rescans}；'
                         f'落盘写回被拦 {self.guard.attempts.count("albums_index.json")} 次（未落盘）')

    def _item_folder_items(self) -> Tuple[float, str]:
        per_page = int(self.settings.get('per_page') or 110)
        sort_by = str(self.settings.get('sort_by') or 'mtime')
        sort_order = str(self.settings.get('sort_order') or 'desc')
        started = time.perf_counter()
        data = self.plugin.listing.list_folder_items('', 1, per_page, sort_by, sort_order)
        elapsed = ms_since(started)
        second_started = time.perf_counter()
        self.plugin.listing.list_folder_items('', 1, per_page, sort_by, sort_order)
        second = ms_since(second_started)
        return elapsed, (f'根目录 {len(data.get("items") or [])} 项 / '
                         f'all_images={len(data.get("all_images") or [])}；'
                         f'同进程第二遍 {second} ms；排序 {sort_by}/{sort_order}，每页 {per_page}')

    def _item_thumbs(self) -> Tuple[float, str]:
        limit = int(self.settings.get('_thumbs_n') or 40)
        entries = self.entries()
        covers = [str(entry.get('direct_cover')) for _rel, entry
                  in sorted(entries.items()) if entry.get('direct_cover')]
        selected = covers[:limit]
        if not selected:
            return 0.0, '没有可用封面（相册索引为空）'
        before = self.guard.attempts.count('thumbs.db')
        started = time.perf_counter()
        hits = 0
        for cover in selected:
            if self.plugin.thumbs.get_thumb_data(cover) is not None:
                hits += 1
        elapsed = ms_since(started)
        generated = self.guard.attempts.count('thumbs.db') - before
        per = round(elapsed / len(selected), 3)
        return elapsed, (f'{len(selected)} 张封面，命中 {hits}，生成但被拦 {generated}，'
                         f'平均 {per} ms/张（含源文件 stat 与 SQLite 读取）')

    def _item_sqlite(self) -> Tuple[float, str]:
        db_path = self.plugin.paths.thumb_db_path
        repeat = 20
        started = time.perf_counter()
        for _ in range(repeat):
            conn = sqlite3.connect(str(db_path), timeout=15)
            conn.close()
        plain = round((time.perf_counter() - started) * 1000 / repeat, 3)
        cache = self.plugin.thumbs.cache
        started = time.perf_counter()
        for _ in range(repeat):
            conn = cache._connect()
            conn.close()
        plugin_conn = round((time.perf_counter() - started) * 1000 / repeat, 3)
        rows = 0
        try:
            conn = sqlite3.connect(str(db_path), timeout=15)
            try:
                row = conn.execute('SELECT COUNT(*) FROM thumbs').fetchone()
                rows = int(row[0]) if row else 0
            finally:
                conn.close()
        except sqlite3.Error:
            rows = 0
        return plugin_conn, (f'{repeat} 次平均：裸连接 {plain} ms / 插件连接（PRAGMA + DDL）'
                             f'{plugin_conn} ms；库内 {rows} 行')


# ----- 报告 -----

def _cache_sizes(plugin: Any) -> str:
    parts = []
    for name in WATCHED_CACHE_FILES:
        path = plugin.paths.cache_dir / name
        try:
            parts.append(f'{name} {path.stat().st_size / 1024 ** 2:.1f} MB')
        except OSError:
            parts.append(f'{name} —')
    return ' · '.join(parts)


def report(bench: Bench, results: Dict[str, Tuple[float, str]], prereq: List[str],
           non_gate: bool = False) -> None:
    if non_gate:
        emit(f'[非门槛口径] 磁盘忙：{bench.disk_sample_ms:.4f} ms/目录'
             f'（预算 ≤ {bench.calibrate_budget:.3f}）；以下数字仅供参考，不得用作门槛')
    emit(f'图库: {bench.root}')
    emit(f'设置: {bench.settings_path if bench.settings_path.exists() else "（未找到，按最小设置运行）"}')
    emit(f'缓存: {_cache_sizes(bench.plugin)}')
    facts = bench.dir_facts()
    if 'diagnose_error' in facts:
        emit(f'目录事实: 诊断不可用（{facts["diagnose_error"]}）')
    else:
        last_pass = facts.get('dir_index_last_pass') or {}
        emit(f'目录事实: entries={facts.get("dirs_cache_entries")} '
             f'usable={facts.get("dirs_snapshot_usable")} '
             f'stale={facts.get("dirs_snapshot_stale")} '
             f'absent={facts.get("dirs_snapshot_absent")} '
             f'walked_at={facts.get("dirs_walked_at")} '
             f'last_pass={last_pass}')
    emit(f'校准: init={bench.init_ms:.1f} ms（预算 ≤ {INIT_BUDGET_MS:.0f} ms）')
    emit(f'      {bench.disk_sample_note()}')
    emit()
    emit(f'{"项":<14}{"ms":>10}  备注')
    for name, (elapsed, note) in results.items():
        suffix = '（前置）' if name in prereq else ''
        emit(f'{name:<14}{elapsed:>10.1f}  {note}{suffix}')
    blocked = {}
    for label in bench.guard.attempts:
        blocked[label] = blocked.get(label, 0) + 1
    emit()
    if bench.gate_flags:
        flags = ' '.join(f'{name}={"OK" if ok else "不成立"}'
                         for name, ok in bench.gate_flags.items())
        emit(f'门槛口径: {flags}')
    emit(f'被拦下的落盘调用: {blocked or "无"}')
    verdict = bench.guard.verify(bench.plugin)
    bypass = [name for name, kind in verdict.items() if kind == 'bypass']
    ambiguous = [name for name, kind in verdict.items() if kind == 'ambiguous']
    if bypass:
        emit(f'只读校验: 失败 —— 这些缓存文件被改写了，且本进程从未尝试写它们: '
             f'{", ".join(bypass)}')
    else:
        emit('只读校验: OK —— dirs_index / albums_index / image_meta / albums_config / '
             'thumbs.db 的 (size, mtime) 均未变化（dirs_index.json 已不读不写，恒为未变化）')
    if ambiguous:
        emit(f'[注意] 运行期间另有进程改写了这些缓存文件（本进程对它们的写已被拦截）: '
             f'{", ".join(ambiguous)}；运行中的 Cubby 实例与本次测量共用同一缓存目录，'
             f'本次数字可能受其干扰')
    if non_gate:
        emit('结论: 本次数字仅供参考（--allow-busy），不得写入基线表的门槛行。')


def main(argv: Optional[List[str]] = None) -> int:
    _force_utf8()
    parser = argparse.ArgumentParser(
        description='目录索引性能基线探针（只读；量真实图库上各阶段毫秒数）')
    parser.add_argument('--root', default=None,
                        help='图库根目录；默认取 .config/plugins/image-viewer.json 的 root_dir')
    parser.add_argument('--settings', default=str(CONFIG_FILE),
                        help='插件设置文件（只读，用于按目录设置与每页数量）')
    parser.add_argument('--only', default=None,
                        help='只跑这些项（逗号分隔）：' + ', '.join(ITEMS))
    parser.add_argument('--thumbs-n', type=int, default=40, help='thumbs 项取多少张封面（默认 40）')
    parser.add_argument('--json', dest='json_out', default=None, help='把结果写入 JSON 文件')
    parser.add_argument('--calibrate-root', default=None,
                        help='校准采样用哪个目录树（默认：图库卷，见头部说明）；换盘采样时'
                             '通常还要配 --calibrate-budget')
    parser.add_argument('--calibrate-budget', type=float, default=DISK_SAMPLE_BUDGET_MS,
                        help=f'校准判忙阈值（ms/目录，两轮取小），默认 {DISK_SAMPLE_BUDGET_MS:.3f}')
    parser.add_argument('--allow-busy', action='store_true',
                        help='磁盘采样超阈值时仍继续测量：输出首行标注"[非门槛口径]"、结果标为'
                             '仅供参考、退出码仍为 0；**这样得到的数字不能写进门槛表**')
    args = parser.parse_args(argv)

    settings_path = Path(args.settings)
    settings = read_local_settings(settings_path)
    root = args.root or str(settings.get('root_dir') or '')
    if not root:
        emit('未指定图库：用 --root 指定，或在 .config/plugins/image-viewer.json 里配置 root_dir')
        return 2
    if not Path(root).is_dir():
        emit(f'图库不存在或不可读: {root}')
        return 2

    selected = [item.strip() for item in args.only.split(',')] if args.only else list(ITEMS)
    unknown = [item for item in selected if item not in ITEMS]
    if unknown:
        emit(f'未知项: {", ".join(unknown)}；可选: {", ".join(ITEMS)}')
        return 2

    settings['_thumbs_n'] = args.thumbs_n
    bench = Bench(root, settings, settings_path)
    calibrate_root = Path(args.calibrate_root) if args.calibrate_root else None
    try:
        bench.build(calibrate_root, float(args.calibrate_budget))
    except Exception as exc:                       # 构造失败就是环境问题，给出可操作信息
        emit(f'构造插件失败: {type(exc).__name__}: {exc}')
        return 1

    # 校准前置：机器忙时任何数字都可能被抬高 2–12 倍，宁可不出数也不出可疑的数
    if bench.init_ms > INIT_BUDGET_MS:
        emit(f'[无效测量] 机器忙：init={bench.init_ms:.1f} ms > {INIT_BUDGET_MS:.0f} ms。')
        emit('  此刻有别的编译 / 测试 / 扫描在抢同一块盘，本次数字作废；')
        emit('  等机器静默后重跑（门槛只认静默机的数字）。')
        return 4
    non_gate = False
    if bench.disk_sample_dirs and bench.disk_sample_ms > bench.calibrate_budget:
        if not args.allow_busy:
            emit(f'[无效测量] 磁盘忙：{bench.disk_sample_dirs} 个目录 '
                 f'{DISK_SAMPLE_ROUNDS} 轮取小 {bench.disk_sample_ms:.4f} ms/目录 > '
                 f'{bench.calibrate_budget:.3f}（静默基线 0.047–0.059）。')
            emit('  init 正常不代表磁盘空闲：别的进程在抢磁头时，stat / walk / thumbs 会被成倍抬高。')
            emit('  本次数字作废，等磁盘静默后重跑；确需参考读数可加 --allow-busy'
                 '（那样得到的数字不能当门槛）。')
            return 4
        non_gate = True

    results: Dict[str, Tuple[float, str]] = {}
    prereq: List[str] = []
    try:
        # init 是其余项的前置：总跑一次；没被选中时在备注里标注，避免它被当成已验收项
        if 'init' not in selected:
            prereq.append('init')
        results['init'] = bench.run('init')
        for name in selected:
            if name == 'init':
                continue
            try:
                results[name] = bench.run(name)
            except Exception as exc:
                results[name] = (0.0, f'跳过：{type(exc).__name__}: {exc}')
    finally:
        report(bench, results, prereq, non_gate=non_gate)

    readonly_ok = not any(kind == 'bypass' for kind in bench.guard.verify(bench.plugin).values())
    if args.json_out:
        verdict = bench.guard.verify(bench.plugin)
        payload = {
            'root': root,
            'cache_condition': 'metadata-warm',
            'non_gate': non_gate,
            'calibration': {'init_ms': bench.init_ms, 'budget_ms': INIT_BUDGET_MS,
                            'disk_sample_ms': bench.disk_sample_ms,
                            'disk_sample_rounds': bench.disk_sample_rounds,
                            'disk_sample_budget_ms': bench.calibrate_budget,
                            'calibrate_root': str(bench.calibrate_root or '')},
            'dir_facts': bench.dir_facts(),
            'gate_flags': bench.gate_flags,
            'items': {name: {'ms': value[0], 'note': value[1]}
                      for name, value in results.items()},
            'blocked_writes': bench.guard.attempts,
            'readonly_ok': readonly_ok,
            'readonly_changed': verdict,
        }
        Path(args.json_out).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                       encoding='utf-8')
        emit(f'\n已写入 {args.json_out}')

    return 0 if readonly_ok else 3


if __name__ == '__main__':
    raise SystemExit(main())
