#!/usr/bin/env python3
"""构建 Android 进程内图像库 libcubby_image.so 并校验 ELF 对齐与依赖。

用法（在任意目录执行）：
    python native/image-ffi/build_android.py
    python native/image-ffi/build_android.py --ndk D:\\Android\\ndk\\28.2.13676358
    python native/image-ffi/build_android.py --targets aarch64-linux-android,x86_64-linux-android

前置：
  - Rust 工具链（native/rust-toolchain.toml 固定）已安装 Android 目标：
      rustup target add aarch64-linux-android x86_64-linux-android
  - Android NDK r26+（推荐 r28+，默认 16 KB 页对齐；本脚本仍显式传
    `-Wl,-z,max-page-size=16384`）。查找顺序：--ndk、ANDROID_NDK_HOME、ANDROID_NDK_ROOT、
    ANDROID_SDK_ROOT/ndk/*、ANDROID_HOME/ndk/*、常见本机 SDK 路径/ndk/*（取版本号最大且
    含 toolchains/llvm/prebuilt/<host>/sysroot 的目录）。

产物：
  - native/target/<triple>/release/libcubby_image.so（Cargo 产物）
  - native/bin/android/<abi>/libcubby_image.so（默认复制目标，--out-dir 可覆盖）
    映射：aarch64-linux-android → arm64-v8a；x86_64-linux-android → x86_64。
  - 校验：PT_LOAD 对齐 ≥ 0x4000（16 KB 页）；NEEDED 为 {libdl.so, libm.so, libc.so}
    的非空子集（不含 GStreamer/Windows 库）；动态导出符号集合精确等于 12 个必需的
    cubby_image_* 符号。只依赖标准库与 NDK 自带 llvm-readelf/llvm-nm。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

NATIVE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUT = NATIVE_DIR / "bin" / "android"
TARGETS = {
    "aarch64-linux-android": {
        "abi": "arm64-v8a",
        "env": "AARCH64_LINUX_ANDROID",
        "clang": "aarch64-linux-android{api}-clang",
        "triple_underscore": "aarch64_linux_android",
    },
    "x86_64-linux-android": {
        "abi": "x86_64",
        "env": "X86_64_LINUX_ANDROID",
        "clang": "x86_64-linux-android{api}-clang",
        "triple_underscore": "x86_64_linux_android",
    },
}
REQUIRED_SYMBOLS = [
    "cubby_image_abi_version",
    "cubby_image_default_limits",
    "cubby_image_cancel_create",
    "cubby_image_cancel_trigger",
    "cubby_image_cancel_free",
    "cubby_image_buffer_free",
    "cubby_image_thumbnail",
    "cubby_image_dimensions",
    "cubby_image_dhash",
    "cubby_image_gif_to_webp",
    "cubby_image_ugoira_to_webp",
    "cubby_image_reorder_strips",
]


def host_tag() -> str:
    if os.name == "nt":
        return "windows-x86_64"
    if sys.platform == "darwin":
        return "darwin-x86_64"
    return "linux-x86_64"


def ndk_usable(path: Path) -> bool:
    base = path / "toolchains" / "llvm" / "prebuilt" / host_tag()
    bin_dir = base / "bin"
    clang = bin_dir / ("clang.exe" if os.name == "nt" else "clang")
    readelf = bin_dir / ("llvm-readelf.exe" if os.name == "nt" else "llvm-readelf")
    nm = bin_dir / ("llvm-nm.exe" if os.name == "nt" else "llvm-nm")
    sysroot_libs = base / "sysroot" / "usr" / "lib"
    return all(tool_path.is_file() for tool_path in (clang, readelf, nm)) and sysroot_libs.is_dir()


def ndk_candidates() -> list[Path]:
    candidates: list[Path] = []
    for key in ("ANDROID_NDK_HOME", "ANDROID_NDK_ROOT"):
        value = os.environ.get(key)
        if value:
            candidates.append(Path(value))
    sdk_roots: list[Path] = []
    for key in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        value = os.environ.get(key)
        if value:
            sdk_roots.append(Path(value))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        sdk_roots.append(Path(local) / "Android" / "Sdk")
    sdk_roots.append(Path.home() / "Android" / "Sdk")
    sdk_roots.extend([Path("/opt/android-sdk"), Path("/usr/lib/android-sdk")])
    for sdk in sdk_roots:
        ndk_root = sdk / "ndk"
        if ndk_root.is_dir():
            def version_key(p: Path) -> tuple[int, ...]:
                return tuple(int(part) for part in re.findall(r"\d+", p.name)) or (-1,)
            for child in sorted(ndk_root.iterdir(), key=version_key, reverse=True):
                if child.is_dir():
                    candidates.append(child)
        if (sdk / "ndk-bundle").is_dir():
            candidates.append(sdk / "ndk-bundle")
    return candidates


def find_ndk(explicit: str | None) -> Path:
    if explicit is not None:
        path = Path(explicit)
        if not ndk_usable(path):
            raise SystemExit(
                f"--ndk 指定的目录不可用: {path}（需要 clang、llvm-readelf、llvm-nm 与 "
                f"toolchains/llvm/prebuilt/{host_tag()}/sysroot/usr/lib；显式指定时不会回退到环境发现）"
            )
        return path.resolve()
    for candidate in ndk_candidates():
        if ndk_usable(candidate):
            return candidate.resolve()
    raise SystemExit(
        "找不到可用的 Android NDK（需要含 toolchains/llvm/prebuilt/"
        f"{host_tag()}/sysroot）。请安装 NDK r28+ 并用 --ndk 或 ANDROID_NDK_HOME 指定。"
    )


def run(cmd: list[str], env: dict[str, str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd))
    result = subprocess.run(cmd, check=False, cwd=str(cwd) if cwd else None, env=env,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        if result.stdout:
            print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        raise SystemExit(f"命令失败（退出码 {result.returncode}）: {' '.join(cmd)}")
    if result.stderr:
        print(result.stderr)
    return result


def tool(ndk: Path, name: str) -> Path:
    base = ndk / "toolchains" / "llvm" / "prebuilt" / host_tag() / "bin"
    for candidate in (base / f"{name}.exe", base / name):
        if candidate.is_file():
            return candidate
    raise SystemExit(f"NDK 工具缺失: {name}（{base}）")


def verify_elf(ndk: Path, so_path: Path, env: dict[str, str]) -> None:
    readelf = tool(ndk, "llvm-readelf")
    program_headers = run([str(readelf), "-l", str(so_path)], env).stdout
    load_aligns: list[int] = []
    for line in program_headers.splitlines():
        stripped = line.strip()
        if stripped.startswith("LOAD"):
            columns = stripped.split()
            # LOAD off virtaddr filesz memsz flags align
            try:
                load_aligns.append(int(columns[-1], 16))
            except (ValueError, IndexError) as exc:
                raise SystemExit(f"无法解析 PT_LOAD 对齐行: {line!r}") from exc
    if not load_aligns:
        raise SystemExit(f"{so_path} 没有 PT_LOAD 段")
    if any(align < 0x4000 for align in load_aligns):
        raise SystemExit(
            f"{so_path} 的 PT_LOAD 对齐不是 16 KB 页：{[hex(a) for a in load_aligns]}"
        )
    print(f"PASS PT_LOAD align >= 0x4000: {[hex(a) for a in load_aligns]}")

    dynamic = run([str(readelf), "-d", str(so_path)], env).stdout
    needed = re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", dynamic)
    allowed_needed = {"libdl.so", "libm.so", "libc.so"}
    forbidden = [name for name in needed if name not in allowed_needed]
    if forbidden or not needed:
        raise SystemExit(
            f"{so_path} 的 NEEDED 必须是非空子集 {sorted(allowed_needed)}，实际为 {needed}"
        )
    print(f"PASS NEEDED: {needed}")

    nm = tool(ndk, "llvm-nm")
    symbols_out = run([str(nm), "-D", "--defined-only", str(so_path)], env).stdout
    exported = set()
    for line in symbols_out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            exported.add(parts[-1])
    expected = set(REQUIRED_SYMBOLS)
    missing = sorted(expected - exported)
    extra = sorted(exported - expected)
    if missing or extra:
        raise SystemExit(
            f"{so_path} 的动态导出符号必须精确等于 {len(REQUIRED_SYMBOLS)} 个必需符号："
            f"缺少={missing} 多余={extra}"
        )
    print(f"PASS exported symbols exactly {len(REQUIRED_SYMBOLS)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ndk", default=None, help="Android NDK 根目录")
    parser.add_argument("--api", type=int, default=26, help="Android API 级别（默认 26，对齐探针 minSdk）")
    parser.add_argument("--targets", default="aarch64-linux-android,x86_64-linux-android",
                        help="逗号分隔的 Rust 目标三元组")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT), help="复制产物目录（默认 native/bin/android）")
    parser.add_argument("--no-copy", action="store_true", help="只构建与校验，不复制产物")
    args = parser.parse_args()

    ndk = find_ndk(args.ndk)
    print(f"NDK: {ndk}")
    targets = [target.strip() for target in args.targets.split(",") if target.strip()]
    if not targets:
        raise SystemExit("--targets 不能为空")
    base_env = dict(os.environ)
    path_entries = [str(Path.home() / ".cargo" / "bin")]
    cargo = shutil.which("cargo")
    if cargo:
        run_cargo = [cargo]
    else:
        cargo_name = "cargo.exe" if os.name == "nt" else "cargo"
        fallback_cargo = Path.home() / ".cargo" / "bin" / cargo_name
        if not fallback_cargo.is_file():
            raise SystemExit(f"找不到 cargo（PATH 与 {fallback_cargo} 均不可用）")
        run_cargo = [str(fallback_cargo)]
    base_env["PATH"] = os.pathsep.join([*path_entries, base_env.get("PATH", "")])
    base_env["ANDROID_NDK_HOME"] = str(ndk)
    base_env["ANDROID_NDK_ROOT"] = str(ndk)
    llvm_bin = ndk / "toolchains" / "llvm" / "prebuilt" / host_tag() / "bin"
    base_env["PATH"] = os.pathsep.join([str(llvm_bin), base_env["PATH"]])

    for target in targets:
        if target not in TARGETS:
            raise SystemExit(f"未登记的目标 {target}；支持: {', '.join(TARGETS)}")
        info = TARGETS[target]
        clang_name = info["clang"].format(api=args.api)
        clang_cmd = llvm_bin / f"{clang_name}.cmd"
        clang_exe = llvm_bin / "clang.exe"
        if os.name == "nt":
            clang_path = clang_exe if clang_exe.is_file() else clang_cmd
        else:
            clang_path = llvm_bin / clang_name
            if not clang_path.is_file():
                clang_path = llvm_bin / f"{clang_name}.cmd"
            if not clang_path.is_file():
                clang_path = llvm_bin / "clang"
        if not clang_path.is_file():
            raise SystemExit(f"找不到 NDK clang: {clang_path}")
        # 用真实 clang 可执行文件作为链接器/编译器，显式传 --target；避免 Windows 上 rustc
        # 直接执行 .cmd 包装脚本的兼容性问题。
        target_flag = f"--target={target}{args.api}"
        env = dict(base_env)
        env[f"CARGO_TARGET_{info['env']}_LINKER"] = str(clang_path)
        env[f"CARGO_TARGET_{info['env']}_RUSTFLAGS"] = (
            f"-C link-arg={target_flag} -C link-arg=-Wl,-z,max-page-size=16384"
        )
        env[f"CC_{info['triple_underscore']}"] = str(clang_path)
        env[f"CFLAGS_{info['triple_underscore']}"] = target_flag
        ar = "llvm-ar.exe" if os.name == "nt" else "llvm-ar"
        env[f"AR_{info['triple_underscore']}"] = str(llvm_bin / ar)
        run(
            [
                *run_cargo,
                "build",
                "--release",
                "--locked",
                "-p",
                "cubby-image-ffi",
                "--target",
                target,
            ],
            env,
            cwd=NATIVE_DIR,
        )
        # Cargo 的 rlib/cdylib 目标名是 cubby_image_ffi（避免与 cubby-image 的
        # libcubby_image.rlib 同名冲突）；复制到交付目录时重命名为 libcubby_image.so。
        so_path = NATIVE_DIR / "target" / target / "release" / "libcubby_image_ffi.so"
        if not so_path.is_file():
            raise SystemExit(f"未找到 Cargo 产物: {so_path}")
        verify_elf(ndk, so_path, env)
        if not args.no_copy:
            dest_dir = Path(args.out_dir) / info["abi"]
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / "libcubby_image.so"
            shutil.copy2(so_path, dest)
            print(f"COPIED {dest} ({dest.stat().st_size} bytes)")
    print("ANDROID BUILD OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
