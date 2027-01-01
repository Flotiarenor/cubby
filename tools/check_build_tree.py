"""校验 PyInstaller 产物目录的内容是否可发布。

配套 tools/check_packaging.py：那个检查的是"收集规则对不对"，这个检查的是
"真正跑完 PyInstaller 之后，产物里到底有没有该有的东西"。

用法：
    python tools/check_build_tree.py <产物目录> [--expect-exe Cubby.exe]

退出码 0 = 通过，1 = 失败。
"""

from __future__ import annotations

import argparse
import ctypes
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    # reconfigure 在 Python 3.7+ 的 TextIOWrapper 上存在，但静态类型 TextIO 未声明；
    # 用 getattr 取值而不是 hasattr+直接调用，既避开类型报错也保持同一语义。
    _reconfigure = getattr(_stream, 'reconfigure', None)
    if callable(_reconfigure):
        _reconfigure(encoding='utf-8', errors='replace')

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = PROJECT_ROOT / 'docs' / 'Releases'
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _spec_common():
    """按文件路径加载 docs/Releases/spec_common.py。

    `docs/Releases` 是构建暂存目录，不是源码树的一部分（`pyrightconfig.json` 的
    extraPaths 不再包含它），因此这里不靠"目录在 sys.path 上"，显式按路径加载。
    """
    path = SPEC_DIR / 'spec_common.py'
    spec = importlib.util.spec_from_file_location('spec_common', path)
    if spec is None or spec.loader is None:
        raise ImportError(f'无法为 {path} 创建加载器')
    module = importlib.util.module_from_spec(spec)
    sys.modules['spec_common'] = module
    spec.loader.exec_module(module)
    return module

# 「只跑 HTTP 服务」的启动器：按构建平台只该有对应那一份，且必须与可执行文件同目录
# （无头/浏览器场景靠它起服务，构建链漏收不会有测试变红，只能在这里判）。
# 非 Windows 产物上的 .sh 还要求可执行位：打包步骤漏了 chmod +x 时用户跑
# ./cubby-web.sh 会报 "Permission denied"，CI 里补 chmod 不能替代对产物的断言。
WEB_ONLY_LAUNCHERS = {'nt': 'Cubby-Web.cmd', 'posix': 'cubby-web.sh'}
WEB_ONLY_LAUNCHER = WEB_ONLY_LAUNCHERS['nt' if os.name == 'nt' else 'posix']


def _platform_name(platform: str | None = None) -> str:
    """平台名（os.name 风格：'nt' / 'posix'）；缺省由当前主机的 os.name 得出。

    平台相关的断言都走这个参数，用例因此在同一台机器上也能验证 nt / posix 两个分支。
    """
    if platform is not None:
        return platform
    return 'nt' if os.name == 'nt' else 'posix'


def _web_only_launcher(platform: str | None = None) -> str:
    return WEB_ONLY_LAUNCHERS[_platform_name(platform)]


# 产物中必须存在的内容（相对产物根目录，用 / 分隔）。本平台的 web-only 启动器、
# 原生内核与许可文件由下面的检查函数按平台键 / spec_common 契约动态追加。
#
# 注意：内核的 Python 源码（shell/backend/*.py）**不会**以源码形式出现 ——
# PyInstaller 把它编译进可执行文件内的 PYZ 归档（配合 base_library.zip）。
# 因此这里只断言"以数据文件形式分发"的东西：前端产物 + 插件目录 + Python 运行时。
REQUIRED = [
    'shell/frontend/dist/index.html',
    'shell/frontend/dist/shell/base.js',
    # Toast 的唯一实现：壳首页与插件引导片段都引它，漏了产物里所有提示都不弹
    'shell/frontend/dist/shell/toast.js',
    # res/ 不被 Vite 处理，靠 spec 单独收集 + /res/* 路由发布；漏了它产物里所有图标 404
    'res/icons/icons.svg',
    'plugins/media-player/manifest.json',
    'plugins/media-player/backend/main.py',
    'base_library.zip',
]

# 产物中绝不允许出现的内容
FORBIDDEN_DIR_NAMES = {'__pycache__', 'node_modules', '.git', '.pytest_cache'}
FORBIDDEN_SUFFIXES = {'.pyc', '.pyo'}
# 用户数据/密钥不得进包
FORBIDDEN_RELATIVE = {'data', '.config'}
# 构建期审计文件：只用于复核构建环境（内容含 pyright / ruff / pyinstaller 之类的
# 构建与开发依赖），不能随包分发。CI 把它写在产物树外的 .build-dist/ 下；这条断言
# 兜住"又被写回产物树"的漂移（zip/tar.gz/安装器都是整目录全收，写进去就会带走）。
FORBIDDEN_TOP_FILES = {'requirements.lock.txt'}


# ── 原生内核：平台键与相对路径来自 shell/backend/native_platform.py ──
def _native_platform_module():
    """按文件路径加载 shell/backend/native_platform.py（与 spec_common 共用同一实现）。"""
    path = PROJECT_ROOT / 'shell' / 'backend' / 'native_platform.py'
    spec = importlib.util.spec_from_file_location('cubby_native_platform', path)
    if spec is None or spec.loader is None:
        raise ImportError(f'无法为 {path} 创建加载器')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def native_kernel_artifact() -> str:
    """产物内当前平台原生内核的相对路径（POSIX，相对产物根）。"""
    platform = _native_platform_module()
    return platform.kernel_relative_path(platform.platform_key())


def native_image_library_artifact() -> str:
    """产物内当前平台进程内 Rust 图像库的相对路径（POSIX，相对产物根，与内核同目录）。"""
    platform = _native_platform_module()
    return platform.image_library_relative_path(platform.platform_key())


def native_mesh_agent_artifact() -> str:
    """产物内当前平台网络伴生进程的相对路径（POSIX，相对产物根）。"""
    platform = _native_platform_module()
    return platform.mesh_agent_relative_path(platform.platform_key())


def native_netd_artifact() -> str:
    """产物内当前平台网络守护进程的相对路径（POSIX，相对产物根）。"""
    platform = _native_platform_module()
    return platform.netd_relative_path(platform.platform_key())


def native_wintun_artifact() -> str | None:
    """产物内当前平台 wintun.dll 的相对路径；非 Windows 返回 None。"""
    platform = _native_platform_module()
    return platform.wintun_relative_path(platform.platform_key())


def _platform_artifact(platform: str, getter_name: str) -> str | None:
    """按 `nt` / `posix` 平台名取对应平台键的产物相对路径（供跨平台断言用）。"""
    module = _native_platform_module()
    key = 'windows-x86_64' if platform == 'nt' else 'linux-x86_64'
    value = getattr(module, getter_name)(key)
    return None if value is None else str(value)


def check_required_files(dist: Path, errors: list, platform: str | None = None) -> None:
    """静态必需文件 + 本平台的 web-only 启动器。"""
    for rel in [*REQUIRED, _web_only_launcher(platform)]:
        if not (dist / rel).is_file():
            errors.append(f'产物缺少必需文件: {rel}')


def check_native_kernel(dist: Path, errors: list, platform: str | None = None,
                        kernel_rel: str | None = None) -> None:
    """产物必须带当前平台的原生内核；非 Windows 产物还要求 POSIX 可执行位。

    `kernel_rel` 可注入（用例用它验证 nt / posix 两个分支）；缺省按 native_platform
    取当前平台键对应的产物路径。
    """
    plat = _platform_name(platform)
    if kernel_rel is None:
        try:
            kernel_rel = native_kernel_artifact()
        except Exception as e:
            errors.append(f'无法确定当前平台的原生内核产物路径: {e}')
            return
    path = dist / kernel_rel
    if not path.is_file() or path.stat().st_size <= 0:
        errors.append(f'产物缺少或为空的原生内核: {kernel_rel}'
                      f'（当前平台 {plat}；打包前要构建内核并随包收集）')
        return
    if plat != 'nt' and not os.access(path, os.X_OK):
            errors.append(f'产物里的原生内核 {kernel_rel} 没有可执行位'
                          f'（Linux 打包步骤漏了保持或补上 chmod +x，内核进程会起不来）')


def check_native_image_library(dist: Path, errors: list,
                               image_rel: str | None = None,
                               platform: str | None = None,
                               verify_abi: bool = False) -> None:
    """产物必须带当前平台的进程内 Rust 图像库（桌面 Python 经 ctypes 加载）。

    当 ``verify_abi=True`` 且目标平台与当前运行平台一致时，用 ``ctypes.CDLL``
    加载该库并校验 ``cubby_image_abi_version() == 1``。
    """
    if image_rel is None:
        try:
            image_rel = native_image_library_artifact()
        except Exception as e:
            errors.append(f'无法确定当前平台的进程内图像库产物路径: {e}')
            return
    path = dist / image_rel
    if not path.is_file() or path.stat().st_size <= 0:
        errors.append(f'产物缺少进程内图像库: {image_rel}'
                      f'（打包前要随 tools/build_native.py 构建并收集；运行时图像能力依赖它）')
        return
    if not verify_abi or _platform_name(platform) != _platform_name():
        return
    try:
        lib = ctypes.CDLL(str(path))
        abi_fn = lib.cubby_image_abi_version
        abi_fn.argtypes = []
        abi_fn.restype = ctypes.c_uint32
        version = int(abi_fn())
    except Exception as e:
        errors.append(f'进程内图像库加载失败: {image_rel}（{e}）')
        return
    if version != 1:
        errors.append(f'进程内图像库 ABI 版本不匹配: {image_rel}（期望 1，实际 {version}）')


def check_native_mesh_agent(dist: Path, errors: list, platform: str | None = None,
                           mesh_agent_rel: str | None = None) -> None:
    """产物必须带当前平台的网络伴生进程；非 Windows 产物还要求 POSIX 可执行位。"""
    plat = _platform_name(platform)
    if mesh_agent_rel is None:
        try:
            resolved = _platform_artifact(plat, 'mesh_agent_relative_path')
            if resolved is None:
                raise ValueError('平台映射未给出路径')
            mesh_agent_rel = resolved
        except Exception as e:
            errors.append(f'无法确定当前平台的网络伴生进程产物路径: {e}')
            return
    path = dist / mesh_agent_rel
    if not path.is_file() or path.stat().st_size <= 0:
        errors.append(f'产物缺少或为空的原生网络伴生进程 cubby-mesh-agent: {mesh_agent_rel}'
                      f'（当前平台 {plat}；打包前要随 tools/build_native.py 构建并收集）')
        return
    if plat != 'nt' and not os.access(path, os.X_OK):
        errors.append(f'产物里的网络伴生进程 {mesh_agent_rel} 没有可执行位'
                      f'（Linux 打包步骤漏了保持或补上 chmod +x，伴生进程会起不来）')


def check_native_netd(dist: Path, errors: list, platform: str | None = None,
                      netd_rel: str | None = None) -> None:
    """产物必须带当前平台的网络守护进程；非 Windows 产物还要求 POSIX 可执行位。"""
    plat = _platform_name(platform)
    if netd_rel is None:
        try:
            resolved = _platform_artifact(plat, 'netd_relative_path')
            if resolved is None:
                raise ValueError('平台映射未给出路径')
            netd_rel = resolved
        except Exception as e:
            errors.append(f'无法确定当前平台的网络守护进程产物路径: {e}')
            return
    path = dist / netd_rel
    if not path.is_file() or path.stat().st_size <= 0:
        errors.append(f'产物缺少或为空的原生网络守护进程 cubby-netd: {netd_rel}'
                      f'（当前平台 {plat}；打包前要随 tools/build_native.py 构建并收集）')
        return
    if plat != 'nt' and not os.access(path, os.X_OK):
        errors.append(f'产物里的网络守护进程 {netd_rel} 没有可执行位'
                      f'（Linux 打包步骤漏了保持或补上 chmod +x，守护进程会起不来）')


def check_wintun_dll(dist: Path, errors: list, platform: str | None = None,
                     wintun_rel: str | None = None) -> None:
    """Windows 产物必须带非空的 wintun.dll；非 Windows 产物不要求该驱动。"""
    plat = _platform_name(platform)
    if plat != 'nt':
        return
    if wintun_rel is None:
        try:
            resolved = _platform_artifact(plat, 'wintun_relative_path')
            if resolved is None:
                raise ValueError('平台映射未给出路径')
            wintun_rel = resolved
        except Exception as e:
            errors.append(f'无法确定当前平台的 wintun.dll 产物路径: {e}')
            return
    if wintun_rel is None:
        errors.append('无法确定 Windows 产物里的 wintun.dll 路径')
        return
    path = dist / wintun_rel
    if not path.is_file() or path.stat().st_size <= 0:
        errors.append(f'产物缺少 wintun.dll 或文件为空: {wintun_rel}'
                      f'（Windows 虚拟网卡服务依赖该驱动）')


def check_native_net_binaries(dist: Path, errors: list, platform: str | None = None,
                              mesh_agent_rel: str | None = None,
                              netd_rel: str | None = None,
                              wintun_rel: str | None = None) -> None:
    """产物必须带网络伴生进程、守护进程与 Windows 下的 wintun.dll。"""
    plat = _platform_name(platform)
    check_native_mesh_agent(dist, errors, platform=plat, mesh_agent_rel=mesh_agent_rel)
    check_native_netd(dist, errors, platform=plat, netd_rel=netd_rel)
    if plat == 'nt' and wintun_rel is None:
        wintun_rel = _platform_artifact('nt', 'wintun_relative_path')
    check_wintun_dll(dist, errors, platform=plat, wintun_rel=wintun_rel)


SCATTERED_LICENSE_DIRS = ('licenses/python', 'licenses/rust', 'licenses/wintun')
LICENSE_ARTIFACT_REASONS = {
    'licenses/LICENSE': '项目自身许可正文',
    'licenses/NOTICE': '项目版权声明',
    'licenses/THIRD_PARTY_NOTICES.md': '第三方许可声明',
    'licenses/THIRD_PARTY_LICENSES.txt': '第三方许可聚合全文',
}


def check_licenses(dist: Path, errors: list,
                   license_paths: list[str] | None = None) -> None:
    """产物必须带 4 个非空许可文件，且不得再残留零散的原始许可子目录。"""
    if license_paths is None:
        try:
            license_paths = list(_spec_common().license_artifact_paths())
        except Exception as e:
            errors.append(f'无法读取 spec_common 的许可清单: {e}')
            return
    for rel in license_paths:
        reason = LICENSE_ARTIFACT_REASONS.get(rel, '契约清单列出的许可文件')
        path = dist / rel
        if not path.is_file():
            errors.append(f'产物缺少许可文件: {rel}（{reason}要随安装树分发）')
            continue
        if path.stat().st_size <= 0:
            errors.append(f'产物许可文件为空: {rel}（{reason}不能为空）')
    for rel in SCATTERED_LICENSE_DIRS:
        if (dist / rel).exists():
            errors.append(
                f'产物不应再残留零散的许可目录: {rel}'
                f'（发布包只分发 licenses/ 下的 4 个许可文件）'
            )
    licenses_dir = dist / 'licenses'
    if licenses_dir.is_dir():
        expected_set = {Path(rel).as_posix() for rel in license_paths}
        for file_path in sorted(p for p in licenses_dir.rglob('*') if p.is_file()):
            rel = file_path.relative_to(dist).as_posix()
            if any(rel.startswith(prefix + '/') for prefix in SCATTERED_LICENSE_DIRS):
                continue
            if rel not in expected_set:
                errors.append(
                    f'产物 licenses/ 含契约外文件: {rel}'
                    f'（发布包只分发契约清单内的许可文件）'
                )


def _pyz_module_names(exe: Path) -> set:
    """读出 PyInstaller 可执行文件里 PYZ 归档的模块名集合。

    PYZ 只装纯 Python 模块；C 扩展（.so/.pyd）作为二进制收集，不在这里。
    """
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

    reader = CArchiveReader(str(exe))
    toc = getattr(reader, 'toc', None)
    if toc is None:
        raise RuntimeError('无法读取 CArchive TOC')
    names = list(toc.keys()) if hasattr(toc, 'keys') else [entry[0] for entry in toc]
    pyz = [str(n) for n in names if str(n).lower().endswith('.pyz')]
    if not pyz:
        raise RuntimeError('可执行文件里没有 PYZ 归档')

    with tempfile.NamedTemporaryFile(suffix='.pyz', delete=False) as tf:
        tf.write(bytes(reader.extract(pyz[0])))
        tmp_path = Path(tf.name)
    try:
        return set(ZlibArchiveReader(str(tmp_path)).toc.keys())
    finally:
        tmp_path.unlink(missing_ok=True)


def check_pyz_covers_hidden_imports(exe: Path, errors: list) -> None:
    """冻结后的 PYZ 必须真的含有 HIDDEN_IMPORTS 里那些纯 Python 模块。

    为什么需要：`HIDDEN_IMPORTS` 只是"请求"，PyInstaller 找不到模块时只打一条
    warning 就跳过（chardet 就漏过：requirements.txt 没声明 → 干净环境里没装 →
    包是打出来了，但运行时 import 失败）。静态检查靠 check_packaging.py，
    这个检查看的是**真正打出来的产物**。
    """
    try:
        HIDDEN_IMPORTS = _spec_common().HIDDEN_IMPORTS
    except Exception as e:  # spec 读不到时不当致命错误，静态检查那边会报
        print(f'  [warn] 读不到 HIDDEN_IMPORTS，跳过 PYZ 覆盖检查: {e}')
        return

    try:
        modules = _pyz_module_names(exe)
    except ImportError:
        print('  [warn] 未安装 PyInstaller，跳过 PYZ 覆盖检查')
        return
    except Exception as e:
        errors.append(f'无法解析产物内的 PYZ 归档（{exe.name}）: {e}')
        return

    missing = []
    for name in HIDDEN_IMPORTS:
        spec = importlib.util.find_spec(name)
        if spec is None:
            continue  # 当前环境根本没装：由 check_packaging.py 的依赖声明检查负责
        origin = spec.origin or ''
        if not origin.endswith('.py'):
            continue  # C 扩展（yaml.cyaml / markupsafe._native 等）不以 PYZ 形式收集
        if name not in modules and not any(m.startswith(name + '.') for m in modules):
            missing.append(name)

    for name in sorted(missing):
        errors.append(f'冻结产物里缺少 HIDDEN_IMPORTS 声明的模块: {name}'
                      f'（插件动态 import 会在运行时失败，表现为该插件消失）')


# PYZ 归档里不允许出现的模块（按模块边界判定）。Pillow 已从运行时移除，只保留在
# requirements-dev.txt 供开发/测试夹具使用；产物里的纯 Python 模块与 C 扩展/目录都不得出现。
PYZ_FORBIDDEN_MODULES: tuple[str, ...] = ('PIL',)


def forbidden_pyz_modules(modules: set[str],
                          banned: tuple[str, ...] | list[str] | None = None) -> list[str]:
    """返回 modules 里命中禁用列表的模块名（模块边界：相等或 `<banned>.` 前缀）。"""
    prefixes = tuple(PYZ_FORBIDDEN_MODULES if banned is None else banned)
    return [
        name for name in sorted(modules)
        if any(name == prefix or name.startswith(prefix + '.') for prefix in prefixes)
    ]


def check_pyz_forbidden_modules(exe: Path, errors: list,
                                banned: tuple[str, ...] | list[str] | None = None) -> None:
    """产物 PYZ 里不得含禁用模块；禁用列表为空时不解析产物。"""
    prefixes = tuple(PYZ_FORBIDDEN_MODULES if banned is None else banned)
    if not prefixes:
        return
    try:
        modules = _pyz_module_names(exe)
    except ImportError:
        print('  [warn] 未安装 PyInstaller，跳过 PYZ 禁用模块检查')
        return
    except Exception as e:
        errors.append(f'无法解析产物内的 PYZ 归档（{exe.name}）: {e}')
        return
    for name in forbidden_pyz_modules(modules, prefixes):
        errors.append(f'冻结产物里出现了禁用模块: {name}'
                      f'（命中 PYZ_FORBIDDEN_MODULES，不得随产物分发）')


def check_forbidden_pillow_files(dist: Path, errors: list) -> None:
    """产物树不得包含 Pillow 的 Python 包目录或图像 C 扩展（如 ``_imaging*.pyd/.so``）。"""
    for path in dist.rglob('*'):
        rel = path.relative_to(dist)
        parts = [part.lower() for part in rel.parts]
        is_pillow = any(part in ('pil', 'pillow') for part in parts) or any(
            part.startswith('_imaging') for part in parts
        )
        if is_pillow:
            errors.append(f'产物包含 Pillow 运行时文件: {rel.as_posix()}'
                          f'（运行时图像只允许 Rust C ABI，Pillow 仅开发/测试依赖）')


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description='校验 PyInstaller 产物目录')
    parser.add_argument('dist_dir', help='PyInstaller 产物目录（COLLECT 输出）')
    parser.add_argument('--expect-exe', default=None, help='期望存在的可执行文件名')
    parser.add_argument('--verify-image-abi', action='store_true',
                        help='在匹配平台时用 ctypes 加载进程内图像库并校验 ABI 版本')
    args = parser.parse_args(argv[1:])

    dist = Path(args.dist_dir)
    errors: list = []

    if not dist.is_dir():
        print(f'check_build_tree: FAILED\n  - 产物目录不存在: {dist}')
        return 1

    platform = _platform_name()
    check_required_files(dist, errors, platform)
    check_native_kernel(dist, errors, platform)
    check_native_image_library(dist, errors, platform=platform, verify_abi=args.verify_image_abi)
    check_native_net_binaries(dist, errors, platform=platform)
    check_licenses(dist, errors)

    # Linux 产物必须自带当前解释器的 libpython 共享库：目标发行版不像构建容器那样在
    # 系统路径里有 /usr/local/lib/libpython3.x.so.1.0；缺了它启动直接报 "Failed to
    # load Python shared library"。这里固定为 Linux 发布链的 3.15；只检查 "存在某个
    # libpython" 会被 apt 带来的发行版 Python 骗过。
    if platform != 'nt' and not any(dist.rglob('libpython3.15.so.1.0')):
        errors.append('产物缺少 libpython3.15.so.1.0（启动时会找不到 Python 共享库）')

    # .sh 启动器必须可执行（Windows 没有 POSIX 可执行位，只对非 Windows 产物判）
    launcher_name = _web_only_launcher(platform)
    launcher = dist / launcher_name
    if (platform != 'nt' and launcher.is_file()
            and not os.access(launcher, os.X_OK)):
        errors.append(f'产物里的 {launcher_name} 没有可执行位'
                      f'（打包步骤漏了 chmod +x，用户会报 Permission denied）')

    if args.expect_exe:
        exe = dist / args.expect_exe
        if not exe.is_file():
            errors.append(f'产物缺少可执行文件: {args.expect_exe}')
        else:
            check_pyz_covers_hidden_imports(exe, errors)
            check_pyz_forbidden_modules(exe, errors)

    for path in dist.rglob('*'):
        rel_parts = path.relative_to(dist).parts
        if path.is_dir():
            if path.name in FORBIDDEN_DIR_NAMES:
                errors.append(f'产物包含不该有的目录: {path.relative_to(dist)}')
        elif path.suffix.lower() in FORBIDDEN_SUFFIXES:
            errors.append(f'产物包含字节码文件: {path.relative_to(dist)}')
        if len(rel_parts) == 1 and rel_parts[0] in FORBIDDEN_TOP_FILES:
            errors.append(f'产物包含构建期审计文件: {path.relative_to(dist)}'
                          f'（它只用于审计，不能随包分发）')
        if rel_parts and rel_parts[0] in FORBIDDEN_RELATIVE:
            errors.append(f'产物包含用户数据目录: {path.relative_to(dist)}')
    check_forbidden_pillow_files(dist, errors)

    # 去重（同一个目录名可能在多个层级命中）
    errors = sorted(set(errors))

    if errors:
        print('check_build_tree: FAILED')
        for e in errors[:40]:
            print(f'  - {e}')
        if len(errors) > 40:
            print(f'  ... 另有 {len(errors) - 40} 条')
        return 1

    total_files = sum(1 for p in dist.rglob('*') if p.is_file())
    size_mb = sum(p.stat().st_size for p in dist.rglob('*') if p.is_file()) / (1024 * 1024)
    print(f'check_build_tree: OK（{total_files} 个文件，{size_mb:.1f} MB）')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
