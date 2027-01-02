# -*- mode: python ; coding: utf-8 -*-
"""两个 PyInstaller spec 共享的收集逻辑（Windows / Linux）。

为什么单独抽一个文件：cubby.spec 与 cubby-linux.spec 原本各自复制了一份
`collect_data_files()` / `HIDDEN_IMPORTS`，任何一处改动都容易只改一半（实际已经
出现过：两份的插件收集逻辑都缺过滤）。抽出来后规则只有一份。

spec 文件顶部只要：

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(SPECPATH).resolve()))
    from spec_common import HIDDEN_IMPORTS, collect_data_files, project_root

设计约束（都是踩过的坑）：
  - **前端产物必须存在**：以前 `if frontend_dist.exists():` 会在没有前端时静默跳过，
    产出一个打开白屏的 exe 而构建过程全绿。现在改为直接抛异常，强制失败。
  - **原生二进制必须存在**：只收集当前平台键对应的
    `native/bin/<platform-key>/cubby-kernel(.exe)`、同目录 `cubby_image_ffi.dll` /
    `libcubby_image_ffi.so`、`cubby-mesh-agent(.exe)`、`cubby-netd(.exe)` 以及 Windows
    下的 `wintun.dll`，任一目标产物缺失、平台组合不受支持时同样抛 SystemExit；不整目录扫描，
    `native/target/`、`native/net/target/` 与 `native/bin/` 下其它平台键都不进包。平台键与
    相对路径来自 `shell/backend/native_platform.py`（按文件路径加载，不在这里维护第二份映射）。
  - **许可文件必须存在**：发布包 `licenses/` 只分发 4 个文件——仓库根 `LICENSE` 收到产物
    `licenses/LICENSE`、根 `NOTICE` 收到产物 `licenses/NOTICE`、根 `THIRD_PARTY_NOTICES.md`
    收到产物 `licenses/THIRD_PARTY_NOTICES.md`、由 `tools/build_licenses.py` 去重聚合的
    `licenses/THIRD_PARTY_LICENSES.txt` 收到产物 `licenses/THIRD_PARTY_LICENSES.txt`；
    缺任一或聚合文件为空即抛 SystemExit，与前端产物同一策略。仓库内的
    `licenses/python/**`、`licenses/rust/**`、`licenses/wintun/**` 保留作为审计真相，不再
    原样打进发布包。`license_artifact_paths()` / `artifact_required_paths()` 是纯函数，
    供 check_packaging.py 与 check_build_tree.py 复用，产物契约不写第二份静态列表。
  - **不打 __pycache__/.pyc**：以前 `rglob('*')` 会把插件的字节码缓存一起打进包。
  - **不打运行时数据**：`data/`、`.config/`、`logs/` 属于用户数据，不进发行包。
"""

import fnmatch
import importlib.util
import sys
from pathlib import Path

# ── 需要手动包含的隐藏模块 ──────────────────────────────────────────
# 插件后端由运行时 importlib 动态加载，静态分析看不到这些依赖，必须显式声明。
#
# 规则：插件运行期源码里出现的每一个 shell.backend.* 与第三方模块都要在这里有一份 ——
# 漏掉的表现是"装好后那个插件整个不出现"（运行时 ModuleNotFoundError），构建日志
# 却是全绿的。真实事故：shell.backend.tasks / shell.backend.thumb_cache 漏在这里，
# 只有 image-viewer 与 media-player 用它们，于是用户装完只剩漫画和文档两个插件。
# tools/check_packaging.py 现在会把这条规则当作门禁检查。
#
# 三条口径：
#   - 只登记**运行期** import：`plugins/<name>/tool/**` 是交互式伴侣脚本，collect_data_files
#     照常把它随包分发，但它不在运行期加载，import 不在这里登记（与
#     tests/test_no_print_in_runtime.py 的运行期范围一致）；
#   - 插件后端使用完整点分 import（`from shell.backend.media_kernel import ...` 或
#     `import shell.backend.media_kernel`），并包在 `try/except ImportError` 里回退旧路径；
#     `from shell.backend import <name>` 会被门禁展开成 `shell.backend.<name>` 再判定，
#     `from shell.backend import *` 无法得到确定模块名，门禁直接报错；
#   - 主程序静态图之外的运行期 import（插件后端、函数内 import）都必须登记在这里。
HIDDEN_IMPORTS = [
    'shell.backend.paths',
    'shell.backend.plugin_base',
    'shell.backend.plugin_utils',
    'shell.backend.media_catalog',
    'shell.backend.plugin_manager',
    'shell.backend.settings_store',
    # 插件共享基建：只有 image-viewer / media-player 会 import
    'shell.backend.tasks',
    'shell.backend.thumb_cache',
    # 组件化之后插件后端的共用底座：组件只 import shell.backend（不再互相 load_sibling），
    # 因此这些模块必须显式声明，否则冻结后组件 import 失败、插件整体不加载。
    # 迁移配方见 docs/plugin-backend-layout.md。
    'shell.backend.json_cache',
    'shell.backend.ports',
    # 统一刷新基建（同步 / 校验）：插件声明 freshness_spec() 由壳侧驱动，
    # 但插件自己的兼容入口会 import 它取引擎（image-viewer 的 refresh()），
    # 将来插件直接声明 FsSource 也要能 import
    'shell.backend.freshness',
    'shell.backend.file_server',
    # ── 原生内核门面（S3）──
    # 插件后端按完整点分路径 import media_kernel（try/except ImportError 回退旧路径），
    # native_kernel 是壳侧唯一的进程管理器；两者都是运行期 import，主程序的静态图
    # 看不到插件对它们的动态引用，必须显式登记。
    'shell.backend.native_kernel',
    'shell.backend.media_kernel',
    # 进程内 Rust 图像库 ctypes 适配层：插件后端运行期 import，静态分析看不到。
    'shell.backend.image_native',
    # 插件后端运行期 import 的原子字节写工具。
    'shell.backend.atomic_write',
    # ── group-mesh 协议内核（shell/groupmesh）──
    'shell.groupmesh',
    'shell.groupmesh.agent_bridge',
    'shell.groupmesh.change_notifier',
    'shell.groupmesh.subnet_pool',
    'shell.groupmesh.space_dag',
    'shell.groupmesh.space_roles',
    'shell.groupmesh.file_plane',
    'shell.groupmesh.coordinator',
    'shell.groupmesh.chat_store',
    'shell.groupmesh.chat_blobs',
    'shell.groupmesh.lan_gateway',
    'shell.groupmesh.profile_roles',
    'shell.groupmesh.stickers',
    'shell.groupmesh.activity',
    # group-mesh 活动展示的系统媒体控制读取（Windows 专用；requirements.txt 用
    # sys_platform 标记只在 Windows 安装，Linux 构建只会得到不致命的 hidden import 警告）
    'winrt.runtime',
    'winrt.windows.foundation',
    'winrt.windows.foundation.collections',
    'winrt.windows.media.control',
    'winrt.windows.storage.streams',
    # WASAPI 音频会话检测（已知音乐软件未开启 SMTC 时兜底；Windows 专用）
    'pycaw',
    'pycaw.pycaw',
    'pycaw.api.endpointvolume',
    'comtypes',
    'comtypes.client',
    'psutil',
    'flask.json.provider',
    'werkzeug.serving',
    'jinja2.ext',              # Flask 内部依赖
    'markupsafe._native',
    # 插件动态加载的第三方依赖（运行时图像能力只走 shell.backend.image_native，不含 Pillow）
    'natsort',
    'chardet',
    # document-reader 的 Markdown 渲染（requirements.txt 里与 mdurl 一起声明）
    'markdown_it',
    # document-reader 的正文抽取（documents.py：from html.parser import HTMLParser）
    # 与元数据解析（urllib.parse / xml.etree.ElementTree）。
    # 标准库子模块也要声明：插件源码是作为数据文件随包分发的，PyInstaller 的静态分析
    # 完全看不到它；而"父包 html 进了包"不等于"子模块 html.parser 进了包"。
    # 后两条眼下虽被主程序图顺带带入，但那是**偶然**（requests 用了 urllib.parse），
    # 依赖一旦变化就会静默失效 —— html.parser 正是这么漏的（漏掉的表现是
    # document-reader 整个不加载：No module named 'html.parser'）。
    'html.parser',
    'urllib.parse',
    'xml.etree.ElementTree',
    # document-reader 的朗读引擎：插件后端 importlib 动态加载，静态分析看不到；
    # 漏在这里的表现是"冻结后点朗读报没有可用引擎"（tts_engine 里是函数内 import）
    'edge_tts',
    # manga-library 的禁漫接口客户端（插件内自带实现）
    'requests',
    'Crypto',
    'Crypto.PublicKey._point',
    # 插件运行期用到的标准库子模块（插件源码以数据文件随包分发，静态分析看不到）。
    'concurrent.futures',
    'concurrent.futures.thread',
    'sqlite3',
]

# ── Linux 桌面窗口：PyGObject 绑定（gi + _gi）────────────────────────
# 窗口由 pywebview 的 GTK 后端提供，它要 import gi（Python 绑定）。PyInstaller 的
# 静态分析看不到窗口后端的选择：pywebview 在 guilib.initialize() 里逐个 try 导入
# 平台模块，Linux 分支才轮到 GTK。因此 Linux 构建必须显式声明 gi；漏掉的表现是
# 产物能起 --web-only，开窗时报 "GTK cannot be loaded"。
#
# 只在构建环境真的装了 PyGObject 时才声明：Windows 构建机不装它（Windows 走
# edgechromium 后端），这里返回空列表，Windows 产物不引入绑定。Linux 构建在
# debian:12 容器里先 pip 装 PyGObject，_gi 扩展就是对容器里那份 CPython 编译的，
# 与冻结进产物的解释器 ABI 一致。
#
# GI_OVERRIDE_MODULES 与 GI_REPOSITORY_EXCLUDES 要成对理解：前者是 gi 包里的
# 纯 Python 便捷封装（gi 钩子本来会按 typelib 依赖自动补上，排除钩子后得自己登记），
# 后者是运行时才由系统 typelib 解析的命名空间；系统库靠排除 + 过滤两条规则挡在
# 产物外。
GI_OVERRIDE_MODULES = (
    'gi.overrides.GObject',
    'gi.overrides.Gio',
    'gi.overrides.GLib',
    'gi.overrides.Gdk',
    'gi.overrides.Gtk',
    'gi.overrides.Pango',
    'gi.overrides.GdkPixbuf',
)


def gi_hidden_imports() -> list:
    """构建环境有 PyGObject 时，PyInstaller 需要显式收集的模块。"""
    if importlib.util.find_spec('gi') is None:
        return []
    return ['gi', 'gi.repository', 'gi.overrides', *GI_OVERRIDE_MODULES]


# 分析阶段就排除的 GI 命名空间。它们一旦进入依赖图，PyInstaller 的 gi 钩子会按
# typelib 里记录的 shared-library 把 libgtk-3、libwebkit2gtk 连同整条依赖链
# （pango / harfbuzz / X11 …）收进产物，还会把构建容器里的 typelib 一并打进去。
# 本项目的约束是 GTK / WebKitGTK / glib / girepository 一律由系统提供，产物里只放
# Python 绑定，因此这些命名空间只允许在**运行时**由 gi 的 DynamicImporter 从系统
# typelib 加载，分析阶段不收集 —— 排除它们就等于让 gi 钩子没有触发点。
# 覆盖的是 pywebview GTK 后端导入的命名空间；窗口后端换成别的库时这里要同步。
GI_REPOSITORY_EXCLUDES = (
    'gi.repository.Gtk',
    'gi.repository.Gdk',
    'gi.repository.GLib',
    'gi.repository.Gio',
    'gi.repository.GObject',
    'gi.repository.WebKit2',
    'gi.repository.Soup',
    # gi.overrides.Gdk 里有一条老分支会 import 它（Typelib 里没有 Gdk.Rectangle
    # 时才真正执行，但静态分析看得到）。不排除的话 PyInstaller 会按 cairo 的
    # typelib 把 libcairo.so.2 / libcairo-gobject 与构建机的 cairo-1.0.typelib
    # 一起收进产物。
    'gi.repository.cairo',
)

# 绝不能随产物分发的数据目录前缀（按产物内相对路径匹配）。
# gi 钩子把 typelib 收集到 gi_typelibs/，而 typelib 必须与它描述的库版本匹配：
# 构建容器里的那份落到版本不同的系统上，取 API 时会错位。产物只带 Python 绑定，
# typelib 由用户系统的 girepository 默认搜索路径提供。
SYSTEM_DATA_PREFIXES = ('gi_typelibs/',)

# 必须由系统 dlopen、绝不能进产物的共享库（按产物内 basename 通配）。
# 前 7 个是 glib 家族：同一进程里出现两份 glib 时，GType 与信号注册表互相不认识，
# 表现为开窗后随机崩溃或白屏，GLib 明确不支持这种用法。GTK / WebKitGTK 同理必须
# 与用户系统里的那份一致；把它们一并列出，是为了在 PyInstaller 的 gi 钩子行为变化
# （重新按 typelib 收集共享库）时产物仍然守住"只带 Python 绑定"的边界。
SYSTEM_LIBRARY_PATTERNS = (
    'libgirepository*',        # _gi 的链接依赖：GI 运行时
    'libglib-2.0*',
    'libgobject-2.0*',
    'libgio-2.0*',
    'libgmodule-2.0*',
    'libgthread-2.0*',
    'libffi*',                 # libgirepository 的依赖
    'libgtk-3*',
    'libgdk-3*',
    'libwebkit2gtk-*',
    'libjavascriptcoregtk-*',
    'libsoup-*',
)


def filter_system_libraries(binaries: list) -> list:
    """从 PyInstaller 的 binaries TOC 里剔除 SYSTEM_LIBRARY_PATTERNS 命中的库。

    TOC 每项的第一个元素是产物内相对路径（PyInstaller 6 的三元组），按 basename
    匹配即可，不需要关心它是平铺在根目录还是收在子目录里。返回新的列表，不就地改。
    """
    return [
        entry for entry in binaries
        if not any(
            fnmatch.fnmatch(_basename(str(entry[0])), pattern)
            for pattern in SYSTEM_LIBRARY_PATTERNS
        )
    ]


def _basename(dest: str) -> str:
    """产物内路径的 basename；PyInstaller 在 Windows 上可能给反斜杠。"""
    return dest.replace('\\', '/').rsplit('/', 1)[-1]


def filter_system_data(datas: list) -> list:
    """剔除 SYSTEM_DATA_PREFIXES 命中的数据（gi 钩子收集进来的 typelib）。"""
    return [
        entry for entry in datas
        if not str(entry[0]).replace('\\', '/').startswith(SYSTEM_DATA_PREFIXES)
    ]


# ── 发布包里的「只跑 HTTP 服务」启动器 ───────────────────────────────
# 主程序默认会尝试开桌面窗口；有些场景（NAS / 无头服务器 / 只用浏览器访问）需要
# 一个"只起服务"的入口。两个脚本只做一件事：exec 主程序并透传调用方的参数 +
# --web-only。刻意不加 cd、不探测、不复制降级逻辑 —— 降级判定属于 main.py，
# 抄一份到这里就会与主程序漂移；也不改 cwd，便携模式靠 exe 旁的 portable.txt
# 判定，cwd 必须保持调用方的语义。
# 只随对应平台的产物分发：Windows 给 .cmd，Linux 给 .sh。路径按本文件位置算，
# 不依赖 SPECPATH，两个 spec 调用时不需要传参。
_WEB_ONLY_DIR = Path(__file__).resolve().parent / 'web-only'


def web_only_launchers(platform_name: str | None = None) -> list:
    """当前平台要随包分发的启动器，PyInstaller datas 格式：[(源文件, '.')]。

    目标目录必须是 '.'：PyInstaller 6 用 `.` 表示"产物根目录"，空串会被直接拒绝
    （`Invalid (SRC, DEST_DIR) tuple ... Empty DEST_DIR is not allowed`）—— 这条是
    真实构建里暴露出来的，不是风格选择。放到根目录是为了让启动器与可执行文件同目录：
    `Cubby-Web.cmd` 靠 `%~dp0`、`cubby-web.sh` 靠 `dirname $0` 找到主程序。
    platform_name 仅供门禁脚本验证另一平台的分支，构建时不要传。
    """
    name = sys.platform if platform_name is None else platform_name
    launcher = 'Cubby-Web.cmd' if name.startswith('win') else 'cubby-web.sh'
    return [(str(_WEB_ONLY_DIR / launcher), '.')]


# 收集时要跳过的目录名 / 后缀（构建噪声与用户数据）
_SKIP_DIR_NAMES = {'__pycache__', '.git', '.cache', '.pytest_cache', '.ruff_cache', '.mypy_cache', '.dsh'}
_SKIP_SUFFIXES = {'.pyc', '.pyo', '.pyd', '.log', '.tmp', '.orig', '.rej'}


def project_root(specpath) -> Path:
    """SPECPATH 指向 docs/Releases，项目根是它往上两级。"""
    return Path(specpath).resolve().parent.parent


# ── Windows 可执行文件的版本资源（VS_VERSION_INFO）──────────────────────
# PyInstaller 的 EXE(version=...) 要一个 VSVersionInfo 表达式的文本文件。版本号只有
# 一个来源（pyproject.toml 的 [project].version），构建时读取并生成，不手工维护第二份，
# 也不把生成物入库。资源管理器"属性 → 详细信息"里的文件说明、文件版本、产品名称、
# 产品版本与语言都取自这份资源。
_WINDOWS_FILE_DESCRIPTION = '格子铺（Cubby）桌面应用'
_WINDOWS_PRODUCT_NAME = '格子铺（Cubby）'
_WINDOWS_COMPANY_NAME = 'Flotiarenor'
_WINDOWS_LEGAL_COPYRIGHT = 'Copyright © 2026 Flotiarenor'


def read_project_version(root: Path) -> str:
    """读取 pyproject.toml 的 [project].version（版本号的唯一来源）。"""
    pyproject = root / 'pyproject.toml'
    if not pyproject.is_file():
        raise SystemExit(f'[spec] 缺少 {pyproject}：Windows 版本资源需要从它读取版本号')
    import tomllib
    try:
        version = tomllib.loads(pyproject.read_text(encoding='utf-8'))['project']['version']
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as error:
        raise SystemExit(f'[spec] 无法从 {pyproject} 读取 [project].version: {error}') from error
    if not isinstance(version, str) or not version.strip():
        raise SystemExit(f'[spec] {pyproject} 的 [project].version 不是非空字符串')
    return version.strip()


def windows_file_version(version: str) -> tuple[int, int, int, int]:
    """把 pyproject 的 x.y.z 版本转成 VS_FIXEDFILEINFO 的四段数字。"""
    numbers: list[int] = []
    for part in version.split('.')[:4]:
        digits = ''
        for char in part:
            if not char.isdigit():
                break
            digits += char
        if not digits:
            break
        numbers.append(int(digits))
    if not numbers:
        raise SystemExit(f'[spec] 版本号无法转成 Windows 数字版本: {version!r}')
    numbers.extend([0] * (4 - len(numbers)))
    return (numbers[0], numbers[1], numbers[2], numbers[3])


def render_windows_version_info(version: str) -> str:
    """生成 PyInstaller 的 version 文件内容（VSVersionInfo 表达式，纯文本）。"""
    major, minor, patch, build = windows_file_version(version)
    numeric = f'{major}.{minor}.{patch}.{build}'
    strings = [
        ('CompanyName', _WINDOWS_COMPANY_NAME),
        ('FileDescription', _WINDOWS_FILE_DESCRIPTION),
        ('FileVersion', numeric),
        ('InternalName', 'Cubby'),
        ('LegalCopyright', _WINDOWS_LEGAL_COPYRIGHT),
        ('OriginalFilename', 'Cubby.exe'),
        ('ProductName', _WINDOWS_PRODUCT_NAME),
        ('ProductVersion', version),
    ]
    lines = [
        '# -*- coding: utf-8 -*-',
        '# 由 docs/Releases/spec_common.py 的 render_windows_version_info() 生成，不要手改。',
        'VSVersionInfo(',
        '  ffi=FixedFileInfo(',
        f'    filevers=({major}, {minor}, {patch}, {build}),',
        f'    prodvers=({major}, {minor}, {patch}, {build}),',
        '    mask=0x3f,',
        '    flags=0x0,',
        '    OS=0x40004,',
        '    fileType=0x1,',
        '    subtype=0x0,',
        '    date=(0, 0)',
        '  ),',
        '  kids=[',
        '    StringFileInfo([',
        '      StringTable(',
        "        '080404b0',",
        '        [',
    ]
    for name, value in strings:
        escaped = value.replace('\\', '\\\\').replace("'", "\\'")
        lines.append(f"          StringStruct('{name}', '{escaped}'),")
    lines += [
        '        ]',
        '      )',
        '    ]),',
        "    VarFileInfo([VarStruct('Translation', [2052, 1200])])",
        '  ]',
        ')',
    ]
    return '\n'.join(lines) + '\n'


def windows_version_info(root: Path) -> Path:
    """把版本资源写到 .build/ 下并返回文件路径（供 cubby.spec 的 EXE(version=...) 使用）。"""
    version = read_project_version(root)
    target = root / '.build' / 'cubby-version-info.txt'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_windows_version_info(version), encoding='utf-8')
    return target


def _iter_files(base: Path, root: Path):
    """递归产出 base 下应当打包的文件（相对 root 的路径）。

    跳过 __pycache__ 等缓存目录与 .pyc/.log 等噪声文件；跳过以 . 开头的隐藏路径。
    """
    for path in sorted(base.rglob('*')):
        if not path.is_file():
            continue
        rel = path.relative_to(base)
        if any(part in _SKIP_DIR_NAMES or part.startswith('.') for part in rel.parts[:-1]):
            continue
        if rel.name.startswith('.') or path.suffix.lower() in _SKIP_SUFFIXES:
            continue
        yield path, path.relative_to(root)


# ── 原生内核与许可文件的产物契约（纯函数，门禁与收集共用）──────────────
# spec_common.py 位于 docs/Releases/，仓库根是它往上三级。平台键是构建主机的属性，
# 与 collect_data_files(root) 传入的项目根无关，因此这里按文件路径加载真实仓库里的
# shell/backend/native_platform.py，不在 spec_common 里复写 sys.platform / machine 映射。
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _native_platform_module():
    """按文件路径加载 shell/backend/native_platform.py（平台键与内核相对路径的唯一实现）。"""
    path = _REPO_ROOT / 'shell' / 'backend' / 'native_platform.py'
    spec = importlib.util.spec_from_file_location('cubby_native_platform', path)
    if spec is None or spec.loader is None:
        raise ImportError(f'无法为 {path} 创建加载器')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def native_kernel_relative_path(key: str | None = None) -> str:
    """当前平台内核二进制在仓库内与产物内的相对路径（POSIX）。

    `key` 缺省取 `native_platform.platform_key()`；未知平台键或不支持的平台组合由
    `native_platform` 抛异常，`collect_data_files` 把它转成 `SystemExit` 让构建硬失败。
    """
    platform = _native_platform_module()
    resolved = platform.platform_key() if key is None else key
    return platform.kernel_relative_path(resolved)


def native_image_library_relative_path(key: str | None = None) -> str:
    """当前平台进程内 Rust 图像库在仓库内与产物内的相对路径（POSIX，与内核同目录）。"""
    platform = _native_platform_module()
    resolved = platform.platform_key() if key is None else key
    return platform.image_library_relative_path(resolved)


def native_mesh_agent_relative_path(key: str | None = None) -> str:
    """当前平台网络伴生进程 `cubby-mesh-agent` 在仓库内与产物内的相对路径（POSIX）。"""
    platform = _native_platform_module()
    resolved = platform.platform_key() if key is None else key
    return platform.mesh_agent_relative_path(resolved)


def native_netd_relative_path(key: str | None = None) -> str:
    """当前平台网络守护进程 `cubby-netd` 在仓库内与产物内的相对路径（POSIX）。"""
    platform = _native_platform_module()
    resolved = platform.platform_key() if key is None else key
    return platform.netd_relative_path(resolved)


def native_wintun_relative_path(key: str | None = None) -> str | None:
    """当前平台 Windows 虚拟网卡驱动 `wintun.dll` 的相对路径；非 Windows 返回 None。"""
    platform = _native_platform_module()
    resolved = platform.platform_key() if key is None else key
    return platform.wintun_relative_path(resolved)


def license_artifact_paths(root: Path | None = None) -> list[str]:
    """产物里必须存在的许可文件清单（相对产物根，POSIX）。

    发布产物 `licenses/` 只收集这 4 个文件：根 `LICENSE` 收到 `licenses/LICENSE`、根
    `NOTICE` 收到 `licenses/NOTICE`、根 `THIRD_PARTY_NOTICES.md` 收到
    `licenses/THIRD_PARTY_NOTICES.md`、仓库去重聚合的 `licenses/THIRD_PARTY_LICENSES.txt`
    收到 `licenses/THIRD_PARTY_LICENSES.txt`。仓库里的 `licenses/python/**`、
    `licenses/rust/**` 与 `licenses/wintun/**` 是审计用原始目录，不随发布包分发。
    纯函数：只列相对路径、不读内容；`root` 参数保留给调用方沿用，契约与根目录内容无关。
    check_packaging.py 与 check_build_tree.py 共用这份清单，不各写一份静态列表。
    """
    del root
    return [
        'licenses/LICENSE',
        'licenses/NOTICE',
        'licenses/THIRD_PARTY_NOTICES.md',
        'licenses/THIRD_PARTY_LICENSES.txt',
    ]


def artifact_required_paths(root: Path | None = None) -> list[str]:
    """产物里必须存在的、来自共享收集规则的路径（相对产物根，POSIX）。

    当前平台的内核二进制、进程内 Rust 图像库、网络伴生进程/守护进程、Windows 下的
    `wintun.dll` + 许可声明与许可文本。check_packaging.py 与 check_build_tree.py 的
    "该带的必须带"断言共用这一份清单。
    """
    required = [
        native_kernel_relative_path(),
        native_image_library_relative_path(),
        native_mesh_agent_relative_path(),
        native_netd_relative_path(),
    ]
    wintun_rel = native_wintun_relative_path()
    if wintun_rel is not None:
        required.append(wintun_rel)
    required.extend(license_artifact_paths(root))
    return required


def collect_data_files(root: Path):
    """收集需要随包分发的前端产物、插件目录、原生二进制与许可文件。

    root 为项目根目录。返回 PyInstaller 的 datas 列表 [(源文件, 目标相对目录)]。

    产物落点：
      - 原生二进制：当前平台的 `native/bin/<platform-key>/cubby-kernel(.exe)`、
        `cubby_image_ffi.dll` / `libcubby_image_ffi.so`、`cubby-mesh-agent(.exe)`、
        `cubby-netd(.exe)` 与 Windows 下的 `wintun.dll` 收到产物同名目录；任一缺失或
        不支持的平台组合抛 SystemExit（非 Windows 不收集 `wintun.dll`）。
      - 许可：仓库根 `THIRD_PARTY_NOTICES.md` 收到产物 `licenses/THIRD_PARTY_NOTICES.md`；
        仓库根 `LICENSE` 与 `NOTICE` 收到产物 `licenses/LICENSE` 与 `licenses/NOTICE`；
        仓库去重聚合的 `licenses/THIRD_PARTY_LICENSES.txt` 收到产物
        `licenses/THIRD_PARTY_LICENSES.txt`（缺失或为空抛 SystemExit）；
        仓库里的 `licenses/python/**`、`licenses/rust/**`、`licenses/wintun/**` 原始目录
        保留供审计，不随发布包分发。
      - `native/target/` 与 `native/bin/` 下其它平台键都不收集。
    """
    root = Path(root).resolve()
    datas = []

    # ── 前端构建产物（必须存在，否则产出的 exe 无 UI）──
    frontend_dist = root / 'shell' / 'frontend' / 'dist'
    index_html = frontend_dist / 'index.html'
    if not index_html.is_file():
        raise SystemExit(
            f'[spec] 前端产物缺失: {index_html}\n'
            f'       必须先构建前端（npm ci && npm run build）再打包；\n'
            f'       否则会静默产出一个打开即白屏的安装包。'
        )
    for src, rel in _iter_files(frontend_dist, root):
        datas.append((str(src), str(rel.parent)))

    # ── 仓库级共享资源（res/：目前是图标 sprite）──
    # 与 /shell/* 不同：这批不被 Vite 处理，只由 file_server.py 的 /res/* 路由发布，
    # 所以必须单独收集，否则冻结后图标一律 404（界面只剩文字）。
    res_dir = root / 'res'
    if res_dir.is_dir():
        for src, rel in _iter_files(res_dir, root):
            datas.append((str(src), str(rel.parent)))

    # ── 插件目录（保持 plugins/<name>/... 结构）──
    plugins_dir = root / 'plugins'
    if not plugins_dir.is_dir():
        raise SystemExit(f'[spec] 插件目录不存在: {plugins_dir}')
    for src, rel in _iter_files(plugins_dir, root):
        datas.append((str(src), str(rel.parent)))

    # ── 原生内核（只收当前平台的产物；缺失或平台不支持直接失败）──
    try:
        kernel_rel = native_kernel_relative_path()
    except Exception as e:
        raise SystemExit(
            f'[spec] 无法确定当前平台的原生内核产物（不支持的平台组合或平台键无效）: {e}'
        ) from e
    kernel_path = root / kernel_rel
    if not kernel_path.is_file():
        raise SystemExit(
            f'[spec] 原生内核产物缺失: {kernel_path}\n'
            f'       先在 native/ 下构建内核并复制到 {Path(kernel_rel).parent.as_posix()}/'
            f'（tools/build_native.py）再打包；\n'
            f'       否则安装包里的媒体解析与抽帧会整体不可用。'
        )
    datas.append((str(kernel_path), Path(kernel_rel).parent.as_posix()))

    # ── 进程内 Rust 图像库（与内核同目录；缺失或平台不支持直接失败）──
    try:
        image_lib_rel = native_image_library_relative_path()
    except Exception as e:
        raise SystemExit(
            f'[spec] 无法确定当前平台的进程内图像库产物（不支持的平台组合或平台键无效）: {e}'
        ) from e
    image_lib_path = root / image_lib_rel
    if not image_lib_path.is_file():
        raise SystemExit(
            f'[spec] 进程内图像库产物缺失: {image_lib_path}\n'
            f'       先运行 tools/build_native.py 构建并复制到 '
            f'{Path(image_lib_rel).parent.as_posix()}/ 再打包；\n'
            f'       否则相册尺寸、dHash、GIF/ugoira 与条带重排等运行时图像能力不可用。'
        )
    datas.append((str(image_lib_path), Path(image_lib_rel).parent.as_posix()))

    # ── 原生网络伴生进程与守护进程（与内核同目录；缺失或平台不支持直接失败）──
    try:
        mesh_agent_rel = native_mesh_agent_relative_path()
    except Exception as e:
        raise SystemExit(
            f'[spec] 无法确定当前平台的网络伴生进程产物（不支持的平台组合或平台键无效）: {e}'
        ) from e
    mesh_agent_path = root / mesh_agent_rel
    if not mesh_agent_path.is_file():
        raise SystemExit(
            f'[spec] 原生网络伴生进程产物缺失: {mesh_agent_path}\n'
            f'       先运行 tools/build_native.py 构建并复制到 '
            f'{Path(mesh_agent_rel).parent.as_posix()}/ 再打包；\n'
            f'       否则分组网络功能不可用。'
        )
    datas.append((str(mesh_agent_path), Path(mesh_agent_rel).parent.as_posix()))

    try:
        netd_rel = native_netd_relative_path()
    except Exception as e:
        raise SystemExit(
            f'[spec] 无法确定当前平台的网络守护进程产物（不支持的平台组合或平台键无效）: {e}'
        ) from e
    netd_path = root / netd_rel
    if not netd_path.is_file():
        raise SystemExit(
            f'[spec] 原生网络守护进程产物缺失: {netd_path}\n'
            f'       先运行 tools/build_native.py 构建并复制到 '
            f'{Path(netd_rel).parent.as_posix()}/ 再打包；\n'
            f'       否则虚拟网卡服务不可用。'
        )
    datas.append((str(netd_path), Path(netd_rel).parent.as_posix()))

    # ── Windows 虚拟网卡驱动（仅 Windows 需要；第三方的已签名 DLL，原样随包分发）──
    try:
        wintun_rel = native_wintun_relative_path()
    except Exception as e:
        raise SystemExit(
            f'[spec] 无法确定当前平台的 wintun.dll 产物（不支持的平台组合或平台键无效）: {e}'
        ) from e
    if wintun_rel is not None:
        wintun_path = root / wintun_rel
        if not wintun_path.is_file():
            raise SystemExit(
                f'[spec] wintun.dll 产物缺失: {wintun_path}\n'
                f'       将官方 wintun.dll 放到 {Path(wintun_rel).parent.as_posix()}/ 再打包；\n'
                f'       缺失时 Windows 虚拟网卡服务无法安装。'
            )
        if wintun_path.stat().st_size <= 0:
            raise SystemExit(
                f'[spec] wintun.dll 产物为空: {wintun_path}\n'
                f'       请替换为有效的官方 wintun.dll 再打包。'
            )
        datas.append((str(wintun_path), Path(wintun_rel).parent.as_posix()))

    # ── 许可声明与许可文本（随安装树分发；产物 licenses/ 只收 4 个文件）──
    notices = root / 'THIRD_PARTY_NOTICES.md'
    if not notices.is_file():
        raise SystemExit(
            f'[spec] 许可声明缺失: {notices}\n'
            f'       THIRD_PARTY_NOTICES.md 是第三方作品许可的单一来源，必须随安装树分发。'
        )
    datas.append((str(notices), 'licenses'))
    license_path = root / 'LICENSE'
    if not license_path.is_file():
        raise SystemExit(
            f'[spec] 项目许可正文缺失: {license_path}\n'
            f'       LICENSE 是项目自身 Apache-2.0 许可的全文，必须随安装树分发（产物 licenses/LICENSE）。'
        )
    datas.append((str(license_path), 'licenses'))
    notice_path = root / 'NOTICE'
    if not notice_path.is_file():
        raise SystemExit(
            f'[spec] 项目版权声明缺失: {notice_path}\n'
            f'       NOTICE 记录项目版权归属与第三方声明入口，必须随安装树分发（产物 licenses/NOTICE）。'
        )
    datas.append((str(notice_path), 'licenses'))
    aggregate_path = root / 'licenses' / 'THIRD_PARTY_LICENSES.txt'
    if not aggregate_path.is_file():
        raise SystemExit(
            f'[spec] 第三方许可聚合文件缺失: {aggregate_path}\n'
            f'       先运行 tools/build_licenses.py 生成 licenses/THIRD_PARTY_LICENSES.txt；\n'
            f'       该文件是发布包唯一随包分发的第三方许可全文，必须随安装树分发。'
        )
    if aggregate_path.stat().st_size <= 0:
        raise SystemExit(
            f'[spec] 第三方许可聚合文件为空: {aggregate_path}\n'
            f'       重新运行 tools/build_licenses.py 生成有效的聚合文件。'
        )
    datas.append((str(aggregate_path), 'licenses'))

    if not datas:
        raise SystemExit('[spec] datas 为空，打包结果将不可用')
    return datas
