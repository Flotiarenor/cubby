"""校验 PyInstaller 产物目录的内容是否可发布。

配套 tools/check_packaging.py：那个检查的是"收集规则对不对"，这个检查的是
"真正跑完 PyInstaller 之后，产物里到底有没有该有的东西"。

用法：
    python tools/check_build_tree.py <产物目录> [--expect-exe Cubby.exe]

退出码 0 = 通过，1 = 失败。
"""

from __future__ import annotations

import argparse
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
WEB_ONLY_LAUNCHER = 'Cubby-Web.cmd' if os.name == 'nt' else 'cubby-web.sh'

# 产物中必须存在的内容（相对产物根目录，用 / 分隔）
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
    WEB_ONLY_LAUNCHER,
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


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description='校验 PyInstaller 产物目录')
    parser.add_argument('dist_dir', help='PyInstaller 产物目录（COLLECT 输出）')
    parser.add_argument('--expect-exe', default=None, help='期望存在的可执行文件名')
    args = parser.parse_args(argv[1:])

    dist = Path(args.dist_dir)
    errors: list = []

    if not dist.is_dir():
        print(f'check_build_tree: FAILED\n  - 产物目录不存在: {dist}')
        return 1

    for rel in REQUIRED:
        if not (dist / rel).is_file():
            errors.append(f'产物缺少必需文件: {rel}')

    # Linux 产物必须自带当前解释器的 libpython 共享库：目标发行版不像构建容器那样在
    # 系统路径里有 /usr/local/lib/libpython3.x.so.1.0；缺了它启动直接报 "Failed to
    # load Python shared library"。这里固定为 Linux 发布链的 3.12（见
    # docs/ci-and-release.md）；只检查 "存在某个 libpython" 会被 apt 带来的 3.11 骗过。
    if os.name != 'nt' and not any(dist.rglob('libpython3.12.so.1.0')):
        errors.append('产物缺少 libpython3.12.so.1.0（启动时会找不到 Python 共享库）')

    # .sh 启动器必须可执行（Windows 没有 POSIX 可执行位，只对非 Windows 产物判）
    launcher = dist / WEB_ONLY_LAUNCHER
    if (os.name != 'nt' and launcher.is_file()
            and not os.access(launcher, os.X_OK)):
        errors.append(f'产物里的 {WEB_ONLY_LAUNCHER} 没有可执行位'
                      f'（打包步骤漏了 chmod +x，用户会报 Permission denied）')

    if args.expect_exe:
        exe = dist / args.expect_exe
        if not exe.is_file():
            errors.append(f'产物缺少可执行文件: {args.expect_exe}')
        else:
            check_pyz_covers_hidden_imports(exe, errors)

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
