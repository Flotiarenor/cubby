"""构建原生内核、图像库与网络二进制并复制到 ``native/bin/<platform-key>/``。

为什么需要它
------------
内核与网络栈分属两个 Rust workspace（``native/`` 与 ``native/net/``），发布与冒烟用的是
``native/bin/<platform-key>/`` 下的二进制：壳侧按平台键定位它，PyInstaller 收集它，产物
断言检查它。手工 ``cargo build`` 之后再手工复制容易漏掉目标目录或平台键。本脚本把两步
固定下来：

1. ``cwd`` 设为 ``<仓库根>/native`` 跑 ``cargo build --release --locked --workspace`` ——
   ``native/rust-toolchain.toml`` 由 rustup 按当前目录向上查找，在仓库根用
   ``--manifest-path`` 调用不会命中固定工具链；
2. ``cwd`` 设为 ``<仓库根>/native/net`` 跑
   ``cargo build --release --locked --bin cubby-netd --bin cubby-mesh-agent``；
3. 把 ``native/target/release/cubby-kernel(.exe)``、进程内图像库
   ``cubby_image_ffi.dll`` / ``libcubby_image_ffi.so``、以及
   ``native/net/target/release/cubby-netd(.exe)`` / ``cubby-mesh-agent(.exe)`` 用
   ``shutil.copy2`` 复制到 ``native/bin/<platform-key>/``（``copy2`` 保留 Linux 上的可执行
   位；Windows 同时从 ``native/net/Cargo.lock`` 锁定的 ``tun-rs`` crate 中提取并校验
   SHA-256 后原样复制官方预编译 ``wintun.dll``，不修改也不重签；它们同目录，运行期
   ``image_native``、``agent_bridge`` 与 PyInstaller 收集规则都按这个位置查找）。

平台键与目标相对路径来自 ``shell/backend/native_platform.py``（按文件路径加载，
不 import 整个 ``shell.backend`` 包）。

用法：
    venv/Scripts/python.exe tools/build_native.py           # 构建并复制
    venv/Scripts/python.exe tools/build_native.py --check   # 只校验产物与协议主版本

``--check`` 校验内核、图像库与网络产物存在：内核运行 ``--version`` 确认输出形如
``<semver> (protocol <major>.<minor>)`` 且协议主版本为 1；图像库可经 ctypes 加载并返回
ABI 版本 1；``cubby-mesh-agent`` 与 ``cubby-netd`` 运行 ``--version`` 退出码为 0；
Windows 还要求 ``wintun.dll`` 存在且非空。
退出码 0 通过；其余失败（cargo 缺失或失败、平台不支持、产物缺失、版本行不符、库不可加载）
以非 0 退出。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType

for _stream in (sys.stdout, sys.stderr):
    # 与其它 tools 脚本同一处理：Windows 控制台默认不是 UTF-8。
    _reconfigure = getattr(_stream, 'reconfigure', None)
    if callable(_reconfigure):
        _reconfigure(encoding='utf-8', errors='replace')

PROJECT_ROOT = Path(__file__).resolve().parents[1]
NATIVE_DIR = PROJECT_ROOT / 'native'
NATIVE_NET_DIR = NATIVE_DIR / 'net'

#: 协议主版本；与内核 hello / capabilities 的 `protocol` 一致。
PROTOCOL_MAJOR = 1

#: 官方 Wintun 0.14.1 amd64 预编译驱动的固定 SHA-256（来自锁定依赖 tun-rs vendor）。
WINTUN_AMD64_SHA256 = 'e5da8447dc2c320edc0fc52fa01885c103de8c118481f683643cacc3220dafce'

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


def _resolve_target() -> tuple[str, str, str] | None:
    """返回（平台键, 内核相对路径, 图像库相对路径）；平台不支持时打印原因并返回 None。"""
    module = _load_native_platform()
    platform_error = getattr(module, 'PlatformKeyError', RuntimeError)
    try:
        key = str(module.platform_key())
        relative = str(module.kernel_relative_path(key))
        image_relative = str(module.image_library_relative_path(key))
    except platform_error as exc:
        print(f'build_native: {exc}', file=sys.stderr)
        return None
    return key, relative, image_relative


def _resolve_network_targets(key: str) -> tuple[str, str, str | None] | None:
    """返回（伴生进程相对路径, 网络守护进程相对路径, wintun.dll 相对路径或 None）。"""
    module = _load_native_platform()
    platform_error = getattr(module, 'PlatformKeyError', RuntimeError)
    try:
        mesh_agent = str(module.mesh_agent_relative_path(key))
        netd = str(module.netd_relative_path(key))
        wintun_raw = module.wintun_relative_path(key)
    except platform_error as exc:
        print(f'build_native: {exc}', file=sys.stderr)
        return None
    wintun = None if wintun_raw is None else str(wintun_raw)
    return mesh_agent, netd, wintun


def app_version() -> str:
    """应用版本号（pyproject.toml 的 [project].version）——原生二进制的版本资源用它。"""
    pyproject = PROJECT_ROOT / 'pyproject.toml'
    try:
        data = tomllib.loads(pyproject.read_text(encoding='utf-8'))
        version = data['project']['version']
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
        raise SystemExit(f'build_native: 无法读取 {pyproject} 的 [project].version: {exc}') from exc
    if not isinstance(version, str) or not version.strip():
        raise SystemExit(f'build_native: {pyproject} 的 [project].version 不是非空字符串')
    return version.strip()


def _cargo_build() -> int:
    cargo = shutil.which('cargo')
    if cargo is None:
        print(
            'build_native: 未找到 cargo；请安装 Rust 工具链并确认 cargo 在 PATH 里'
            '（rustup 默认把它放在用户目录的 .cargo\\bin 下）',
            file=sys.stderr,
        )
        return 1
    print(f'build_native: {cargo} build --release --locked --workspace（cwd={NATIVE_DIR.as_posix()}）')
    # Windows 的原生二进制版本资源需要应用版本号；
    # 它只有一个来源（pyproject.toml），经环境变量交给各 crate 的 build.rs。
    env = os.environ.copy()
    env['CUBBY_APP_VERSION'] = app_version()
    completed = subprocess.run(
        [cargo, 'build', '--release', '--locked', '--workspace'], cwd=NATIVE_DIR, env=env, check=False,
    )
    if completed.returncode != 0:
        print(f'build_native: cargo build 失败（退出码 {completed.returncode}）', file=sys.stderr)
        return completed.returncode
    return 0


def _cargo_build_net() -> int:
    cargo = shutil.which('cargo')
    if cargo is None:
        print(
            'build_native: 未找到 cargo；请安装 Rust 工具链并确认 cargo 在 PATH 里'
            '（rustup 默认把它放在用户目录的 .cargo\\bin 下）',
            file=sys.stderr,
        )
        return 1
    print(
        f'build_native: {cargo} build --release --locked --bin cubby-netd --bin cubby-mesh-agent'
        f'（cwd={NATIVE_NET_DIR.as_posix()}）'
    )
    env = os.environ.copy()
    env['CUBBY_APP_VERSION'] = app_version()
    completed = subprocess.run(
        [cargo, 'build', '--release', '--locked', '--bin', 'cubby-netd', '--bin', 'cubby-mesh-agent'],
        cwd=NATIVE_NET_DIR,
        env=env,
        check=False,
    )
    if completed.returncode != 0:
        print(
            f'build_native: cargo build（native/net）失败（退出码 {completed.returncode}）',
            file=sys.stderr,
        )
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


def _check_image_library(destination: Path, relative: str) -> int:
    """校验宿主动态库存在、非空、可加载且 ABI 版本为 1。"""
    if not destination.is_file() or destination.stat().st_size <= 0:
        print(
            f'build_native: 图像库产物缺失或为空: {relative}；先运行 tools/build_native.py',
            file=sys.stderr,
        )
        return 1
    try:
        import ctypes
        library = ctypes.CDLL(str(destination))
        abi_version = library.cubby_image_abi_version
        abi_version.argtypes = []
        abi_version.restype = ctypes.c_uint32
        version = int(abi_version())
    except (OSError, AttributeError) as exc:
        print(f'build_native: 无法加载图像库 {relative}: {exc}', file=sys.stderr)
        return 1
    if version != 1:
        print(f'build_native: 图像库 ABI 版本为 {version}，期望 1（{relative}）', file=sys.stderr)
        return 1
    print(f'build_native: OK（{relative} → cubby-image ABI {version}）')
    return 0


def _check_net_binary(destination: Path, relative: str) -> int:
    """校验原生网络二进制存在且 ``--version`` 退出码为 0。"""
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
    print(f'build_native: OK（{relative} → {line or "exit 0"}）')
    return 0


def _locate_wintun_source() -> Path | None:
    """从 ``native/net/Cargo.lock`` 锁定的 ``tun-rs`` crate 定位并校验官方 ``wintun.dll``。"""
    cargo = shutil.which('cargo')
    if cargo is None:
        print('build_native: 未找到 cargo，无法定位锁定依赖中的 wintun.dll', file=sys.stderr)
        return None
    completed = subprocess.run(
        [cargo, 'metadata', '--locked', '--format-version', '1'],
        cwd=NATIVE_NET_DIR,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or '').strip()
        print(f'build_native: cargo metadata（native/net）失败: {detail}', file=sys.stderr)
        return None
    try:
        metadata = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        print(f'build_native: 无法解析 cargo metadata 输出: {exc}', file=sys.stderr)
        return None
    for pkg in metadata.get('packages', []):
        if pkg.get('name') != 'tun-rs':
            continue
        manifest = pkg.get('manifest_path')
        if not isinstance(manifest, str) or not manifest:
            continue
        vendor_root = Path(manifest).parent / 'vendor'
        candidates = sorted(vendor_root.glob('wintun-*/amd64.dll'))
        for candidate in candidates:
            if not candidate.is_file():
                continue
            digest = hashlib.sha256(candidate.read_bytes()).hexdigest().lower()
            if digest != WINTUN_AMD64_SHA256:
                print(
                    f'build_native: wintun.dll SHA-256 不匹配: {candidate} '
                    f'（实际 {digest}，期望 {WINTUN_AMD64_SHA256}）',
                    file=sys.stderr,
                )
                return None
            return candidate
    print(
        'build_native: 未在锁定的 tun-rs 依赖中找到 vendor/wintun-*/amd64.dll',
        file=sys.stderr,
    )
    return None


def _check_wintun(destination: Path, relative: str) -> int:
    """校验 Windows 虚拟网卡驱动存在且非空。"""
    if not destination.is_file() or destination.stat().st_size <= 0:
        print(
            f'build_native: wintun.dll 产物缺失或为空: {relative}；'
            '请把官方 wintun.dll 放到该位置后再打包',
            file=sys.stderr,
        )
        return 1
    print(f'build_native: OK（{relative} → {destination.stat().st_size} 字节）')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='构建 cubby-kernel、cubby-image-ffi、cubby-netd 与 cubby-mesh-agent '
                    '并复制到 native/bin/<platform-key>/'
    )
    parser.add_argument(
        '--check',
        action='store_true',
        help='不构建，只校验内核与图像库已复制且版本/ABI 可用',
    )
    args = parser.parse_args(argv)

    resolved = _resolve_target()
    if resolved is None:
        return 1
    key, relative, image_relative = resolved
    network = _resolve_network_targets(key)
    if network is None:
        return 1
    mesh_agent_relative, netd_relative, wintun_relative = network
    destination = PROJECT_ROOT / relative
    image_destination = PROJECT_ROOT / image_relative
    mesh_agent_destination = PROJECT_ROOT / mesh_agent_relative
    netd_destination = PROJECT_ROOT / netd_relative
    if args.check:
        kernel_code = _check(destination, relative)
        image_code = _check_image_library(image_destination, image_relative)
        mesh_agent_code = _check_net_binary(mesh_agent_destination, mesh_agent_relative)
        netd_code = _check_net_binary(netd_destination, netd_relative)
        wintun_code = 0
        if wintun_relative is not None:
            wintun_code = _check_wintun(PROJECT_ROOT / wintun_relative, wintun_relative)
        return kernel_code or image_code or mesh_agent_code or netd_code or wintun_code

    code = _cargo_build()
    if code != 0:
        return code
    code = _cargo_build_net()
    if code != 0:
        return code
    source = NATIVE_DIR / 'target' / 'release' / destination.name
    if not source.is_file():
        print(f'build_native: cargo 产物不存在: {source}', file=sys.stderr)
        return 1
    image_source = NATIVE_DIR / 'target' / 'release' / image_destination.name
    if not image_source.is_file():
        print(f'build_native: cargo 图像库产物不存在: {image_source}', file=sys.stderr)
        return 1
    network_release_dir = NATIVE_NET_DIR / 'target' / 'release'
    mesh_agent_source = network_release_dir / Path(mesh_agent_relative).name
    if not mesh_agent_source.is_file():
        print(f'build_native: cargo 网络伴生进程产物不存在: {mesh_agent_source}', file=sys.stderr)
        return 1
    netd_source = network_release_dir / Path(netd_relative).name
    if not netd_source.is_file():
        print(f'build_native: cargo 网络守护进程产物不存在: {netd_source}', file=sys.stderr)
        return 1
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    print(f'build_native: 已复制到 {relative}（平台键 {key}）')
    shutil.copy2(image_source, image_destination)
    print(f'build_native: 已复制到 {image_relative}（平台键 {key}）')
    shutil.copy2(mesh_agent_source, mesh_agent_destination)
    print(f'build_native: 已复制到 {mesh_agent_relative}（平台键 {key}）')
    shutil.copy2(netd_source, netd_destination)
    print(f'build_native: 已复制到 {netd_relative}（平台键 {key}）')
    if wintun_relative is not None:
        wintun_source = _locate_wintun_source()
        if wintun_source is None:
            return 1
        wintun_destination = PROJECT_ROOT / wintun_relative
        shutil.copy2(wintun_source, wintun_destination)
        print(f'build_native: 已复制到 {wintun_relative}（平台键 {key}）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
