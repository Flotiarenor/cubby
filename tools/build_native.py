"""构建原生内核 sidecar 并复制到 ``native/bin/<platform-key>/``。

为什么需要它
------------
内核是 Rust workspace（``native/``），发布与冒烟用的是 ``native/bin/<platform-key>/``
下的二进制：壳侧按平台键定位它，PyInstaller 收集它，产物断言检查它。手工 ``cargo
build`` 之后再手工复制容易漏掉目标目录或平台键。本脚本把两步固定下来：

1. ``cwd`` 设为 ``<仓库根>/native`` 跑 ``cargo build --release --locked`` ——
   ``native/rust-toolchain.toml`` 由 rustup 按当前目录向上查找，在仓库根用
   ``--manifest-path`` 调用不会命中固定工具链；
2. 把 ``native/target/release/cubby-kernel(.exe)`` 用 ``shutil.copy2`` 复制到
   ``native/bin/<platform-key>/``（``copy2`` 保留 Linux 上的可执行位）。

平台键与目标相对路径来自 ``shell/backend/native_platform.py``（按文件路径加载，
不 import 整个 ``shell.backend`` 包）。

用法：
    venv/Scripts/python.exe tools/build_native.py           # 构建并复制
    venv/Scripts/python.exe tools/build_native.py --check   # 只校验产物与协议主版本

``--check`` 校验产物存在，并运行 ``--version`` 确认输出形如
``<semver> (protocol <major>.<minor>)``、且协议主版本为 1。退出码 0 通过；其余失败
（cargo 缺失或失败、平台不支持、产物缺失、版本行不符）以非 0 退出。
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

for _stream in (sys.stdout, sys.stderr):
    # 与其它 tools 脚本同一处理：Windows 控制台默认不是 UTF-8。
    _reconfigure = getattr(_stream, 'reconfigure', None)
    if callable(_reconfigure):
        _reconfigure(encoding='utf-8', errors='replace')

PROJECT_ROOT = Path(__file__).resolve().parents[1]
NATIVE_DIR = PROJECT_ROOT / 'native'

#: 协议主版本；与内核 hello / capabilities 的 `protocol` 一致。
PROTOCOL_MAJOR = 1

_VERSION_LINE = re.compile(r'^(?P<version>\d+\.\d+\.\d+) \(protocol (?P<major>\d+)\.(?P<minor>\d+)\)$')


def _load_native_platform() -> ModuleType:
    """按文件路径加载 ``shell/backend/native_platform.py``。"""
    path = PROJECT_ROOT / 'shell' / 'backend' / 'native_platform.py'
    spec = importlib.util.spec_from_file_location('cubby_native_platform', path)
    if spec is None or spec.loader is None:
        raise ImportError(f'无法为 {path} 创建加载器')
    module = importlib.util.module_from_spec(spec)
    sys.modules['cubby_native_platform'] = module
    spec.loader.exec_module(module)
    return module


def _resolve_target() -> tuple[str, str] | None:
    """返回（平台键, 仓库内相对路径）；平台不支持时打印原因并返回 None。"""
    module = _load_native_platform()
    platform_error = getattr(module, 'PlatformKeyError', RuntimeError)
    try:
        key = str(module.platform_key())
        relative = str(module.kernel_relative_path(key))
    except platform_error as exc:
        print(f'build_native: {exc}', file=sys.stderr)
        return None
    return key, relative


def _cargo_build() -> int:
    cargo = shutil.which('cargo')
    if cargo is None:
        print(
            'build_native: 未找到 cargo；请安装 Rust 工具链并确认 cargo 在 PATH 里'
            '（rustup 默认把它放在用户目录的 .cargo\\bin 下）',
            file=sys.stderr,
        )
        return 1
    print(f'build_native: {cargo} build --release --locked（cwd={NATIVE_DIR.as_posix()}）')
    completed = subprocess.run([cargo, 'build', '--release', '--locked'], cwd=NATIVE_DIR, check=False)
    if completed.returncode != 0:
        print(f'build_native: cargo build 失败（退出码 {completed.returncode}）', file=sys.stderr)
        return completed.returncode
    return 0


def _check(destination: Path, relative: str) -> int:
    """校验产物存在，且 ``--version`` 的协议主版本为 1。"""
    if not destination.is_file():
        print(
            f'build_native: 产物不存在: {relative}；先运行 tools/build_native.py',
            file=sys.stderr,
        )
        return 1
    try:
        completed = subprocess.run(
            [str(destination), '--version'],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f'build_native: 无法运行产物 {relative}: {exc}', file=sys.stderr)
        return 1
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or '').strip()
        print(f'build_native: 产物 --version 退出码 {completed.returncode}: {detail}', file=sys.stderr)
        return 1
    line = completed.stdout.strip()
    match = _VERSION_LINE.match(line)
    if match is None:
        print(
            f'build_native: --version 输出不符合 "<semver> (protocol <major>.<minor>)": {line!r}',
            file=sys.stderr,
        )
        return 1
    if int(match.group('major')) != PROTOCOL_MAJOR:
        print(
            f'build_native: 产物协议主版本为 {match.group("major")}，期望 {PROTOCOL_MAJOR}',
            file=sys.stderr,
        )
        return 1
    print(f'build_native: OK（{relative} → {line}）')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='构建 cubby-kernel（cargo build --release --locked）并复制到 native/bin/<platform-key>/'
    )
    parser.add_argument(
        '--check',
        action='store_true',
        help='不构建，只校验已复制的产物存在且 --version 的协议主版本为 1',
    )
    args = parser.parse_args(argv)

    resolved = _resolve_target()
    if resolved is None:
        return 1
    key, relative = resolved
    destination = PROJECT_ROOT / relative
    if args.check:
        return _check(destination, relative)

    code = _cargo_build()
    if code != 0:
        return code
    source = NATIVE_DIR / 'target' / 'release' / destination.name
    if not source.is_file():
        print(f'build_native: cargo 产物不存在: {source}', file=sys.stderr)
        return 1
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    print(f'build_native: 已复制到 {relative}（平台键 {key}）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
