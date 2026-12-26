#!/usr/bin/env python3
"""media-player 媒体库维护工具：重复文件 / 歌词对照。

为什么放在插件目录里：它读的媒体库根（<媒体库根>/.cache/media_index.json 所在目录）
与音频扩展名口径都属于本插件，规则一变就在同一个提交里改完。
插件运行时不会加载本文件，它只在命令行被调用，因此不需要登记 HIDDEN_IMPORTS。

子命令一律「默认预演、加 --apply 才动手」：

    dups [--apply] [--ignore-content]
        同一目录下「名字只多一对括号后缀」(xxx) 且大小 + MD5 相同的文件视为重复，
        保留没有括号的那个（移植自原 Remove-DupTracks.ps1）。--apply 才真删。

    lrc [--apply]
        歌词与音频对照：成对 / 缺少 lrc / 多余 lrc 三项计数，写 缺少lrc.txt 与
        多余lrc.txt（沿用旧 .bat 的格式）。--apply 时把多余的 .lrc 移到
        <根目录>\\_多余lrc\\，**不删除任何文件**。

    --selftest
        在临时目录造用例，自检 dups 与 lrc 的判定（不碰媒体库）。

媒体库根目录的解析顺序（命中即打印来源）：--root、CUBBY_HOME、脚本上三级
（开发模式 = 仓库根）、exe 同级（便携模式）、用户数据根（冻结模式的默认位置：
Windows `%LOCALAPPDATA%\\Cubby`、其他平台 `$XDG_DATA_HOME/cubby`）。注意冻结模式下
用户数据不在安装目录里（除非放了便携标记），所以不能只按脚本位置推断。

本工具不读写音频标签，也不读取标签库；Cubby 运行时与打包产物同样不依赖任何第三方标签库。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
CONFIG_REL = Path('.config') / 'plugins' / 'media-player.json'

# 插件认识的音频扩展名，并上旧 .bat 里的 .oga（插件不认它，但歌词配对必须认）
AUDIO_EXTS = {'.mp3', '.flac', '.wav', '.aac', '.ogg', '.oga', '.wma', '.m4a', '.opus', '.ape', '.wv'}
LRC_QUARANTINE = '_多余lrc'
MISSING_LRC_TXT = '缺少lrc.txt'
ORPHAN_LRC_TXT = '多余lrc.txt'
UNMOVED_LRC_TXT = '未能移动.txt'
DUP_SUFFIX_RE = re.compile(r'^(.+?)\s*[\(（][^\)）]*[\)）]\s*$')


def _utf8_stdout():
    # sys.stdout 的静态类型是 TextIO，`reconfigure` 只有 TextIOWrapper 才有；
    # 重定向到管道/文件时确实可能没有，所以既 cast 又保留 AttributeError 兜底。
    stream = cast(Any, sys.stdout)
    try:
        stream.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass


# ===== 媒体库根目录：读格子铺自己的配置，不靠脚本位置猜 =====

def config_candidates() -> list[Path]:
    candidates = []
    home = os.environ.get('CUBBY_HOME', '').strip()
    if home:
        candidates.append(Path(home).expanduser() / CONFIG_REL)
    # 开发模式：plugins/media-player/tool/ 往上三级就是仓库根
    candidates.append(PLUGIN_ROOT.parent.parent / CONFIG_REL)
    # 便携模式：数据在 exe 旁边（打包解包目录是临时目录，不能用来找配置）
    candidates.append(Path(sys.executable).resolve().parent / CONFIG_REL)
    # 冻结模式的默认数据根：与安装位置无关。判据与 shell/backend/paths.py 的
    # default_user_data_dir() 相同，这里刻意不 import 它 —— 本工具要能在装好的机器上
    # 直接跑，而那里没有 shell/ 源码。
    if os.name == 'nt':
        for var in ('LOCALAPPDATA', 'APPDATA'):
            base = os.environ.get(var, '').strip()
            if base:
                candidates.append(Path(base) / 'Cubby' / CONFIG_REL)
        candidates.append(Path.home() / 'AppData' / 'Local' / 'Cubby' / CONFIG_REL)
    else:
        xdg = os.environ.get('XDG_DATA_HOME', '').strip()
        base = Path(xdg).expanduser() if xdg else Path.home() / '.local' / 'share'
        candidates.append(base / 'cubby' / CONFIG_REL)
    unique = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique


def resolve_library(explicit: str | None) -> dict:
    """返回 {'root': 媒体库根, 'roots': 所有媒体根, 'config': 用了哪份配置}。"""
    if explicit:
        root = Path(explicit).expanduser().resolve()
        if not root.is_dir():
            sys.exit(f'媒体库目录不存在：{root}')
        print(f'媒体库根：{root}（来自 --root）')
        return {'root': root, 'roots': [root], 'config': None}

    for config in config_candidates():
        if not config.is_file():
            continue
        try:
            data = json.loads(config.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            print(f'  ! 配置无法解析，跳过 {config}：{exc}')
            continue
        raw = str(data.get('root_dir') or '').strip()
        if not raw:
            listed = [line.strip() for line in str(data.get('media_roots') or '').splitlines() if line.strip()]
            raw = listed[0] if listed else ''
        if not raw:
            continue
        root = Path(raw).expanduser()
        if not root.is_dir():
            print(f'  ! 配置里的 {raw} 不是目录，跳过 {config}')
            continue
        roots = [root]
        for line in str(data.get('media_roots') or '').splitlines():
            candidate = Path(line.strip()).expanduser()
            if line.strip() and candidate.is_dir() and candidate not in roots:
                roots.append(candidate)
        print(f'媒体库根：{root}（来自 {config}）')
        return {'root': root, 'roots': roots, 'config': config}

    looked = '、'.join(str(p) for p in config_candidates())
    sys.exit(f'找不到媒体库目录，依次看过：{looked}\n用 --root <目录> 直接指定。')


# ===== dups：同名括号后缀 + 内容一致 =====

def walk_files(root: Path) -> list[Path]:
    """递归列文件：跳过隐藏目录与 _多余lrc（隔离区不再参与判定）。"""
    found = []
    for current, dir_names, file_names in os.walk(root):
        dir_names[:] = [d for d in dir_names if not d.startswith('.') and d != LRC_QUARANTINE]
        found.extend(Path(current) / name for name in sorted(file_names))
    return found


def _md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def find_dups(paths: list[Path], ignore_content: bool = False) -> list[tuple[Path, list[Path]]]:
    """同一目录 + 同一扩展名，去掉结尾括号后缀后同名；内容（大小 + MD5）也相同才算重复。"""
    originals: dict[tuple[str, str, str], Path] = {}
    for path in paths:
        key = (str(path.parent).lower(), path.stem.lower(), path.suffix.lower())
        originals.setdefault(key, path)

    hashes: dict[Path, str] = {}
    groups: dict[Path, list[Path]] = {}
    for path in paths:
        matched = DUP_SUFFIX_RE.match(path.stem)
        if not matched:
            continue
        base = matched.group(1).strip()
        if not base:
            continue
        original = originals.get((str(path.parent).lower(), base.lower(), path.suffix.lower()))
        if original is None or original == path:
            continue
        if not ignore_content:
            if path.stat().st_size != original.stat().st_size:
                continue
            for candidate in (path, original):
                if candidate not in hashes:
                    hashes[candidate] = _md5(candidate)
            if hashes[path] != hashes[original]:
                continue
        groups.setdefault(original, []).append(path)
    return sorted(groups.items())


def cmd_dups(root: Path, apply: bool, ignore_content: bool) -> int:
    groups = find_dups(walk_files(root), ignore_content)
    if not groups:
        print('没有找到重复文件。')
        return 0

    freed = 0
    total = 0
    for keep, dups in groups:
        print(f'保留 {keep}')
        for dup in dups:
            freed += dup.stat().st_size
            total += 1
            print(f'  删除 {dup}')
            if apply:
                dup.unlink()
    size_mb = round(freed / 1_048_576, 1)
    if apply:
        print(f'已删除 {total} 个重复文件，释放 {size_mb} MB。')
    else:
        print(f'预演：将删除 {total} 个重复文件，释放 {size_mb} MB。加 --apply 才会真正删除。')
    return 0


# ===== lrc：歌词与音频对照 =====

def scan_lyrics(paths: list[Path]) -> dict:
    """成对 / 缺少 lrc / 多余 lrc。判定与旧 .bat 一致（同目录 + 同主名）。"""
    audio = {(str(p.parent).lower(), p.stem.lower()): p for p in paths if p.suffix.lower() in AUDIO_EXTS}
    lrcs = [p for p in paths if p.suffix.lower() == '.lrc']
    lyrics = {(str(p.parent).lower(), p.stem.lower()) for p in lrcs}
    paired = sum(1 for key in audio if key in lyrics)
    missing = [path for key, path in audio.items() if key not in lyrics]
    orphan = [path for path in lrcs if (str(path.parent).lower(), path.stem.lower()) not in audio]
    return {'paired': paired, 'missing': sorted(missing), 'orphan': sorted(orphan)}


def write_listing(path: Path, header: str, items: list[Path]):
    """沿用旧 .bat 的格式：两行 '#' 表头 + 每行一个带引号的完整路径（CRLF、UTF-8）。

    旧 .bat 写出来的是 GBK 编码，这里统一成 UTF-8（插件与仓库其它地方都是 UTF-8）。
    """
    lines = [f'# {header}', '# 每行一个完整路径（带引号，可直接粘到资源管理器地址栏）']
    lines.extend(f'"{item}"' for item in items)
    path.write_text('\r\n'.join(lines) + '\r\n', encoding='utf-8')


def cmd_lrc(root: Path, apply: bool) -> int:
    result = scan_lyrics(walk_files(root))
    write_listing(root / MISSING_LRC_TXT, f'没有同名 .lrc 的音频文件（扫描根目录: {root}）', result['missing'])
    write_listing(root / ORPHAN_LRC_TXT, f'没有同名音频文件的 .lrc（扫描根目录: {root}）', result['orphan'])
    print(f'扫描完成: {root}')
    print(f"  成对        {result['paired']} 对")
    print(f"  缺少 lrc    {len(result['missing'])} 首  -> {MISSING_LRC_TXT}")
    print(f"  多余 lrc    {len(result['orphan'])} 个  -> {ORPHAN_LRC_TXT}")

    if not result['orphan']:
        print('\n没有多余的 .lrc，无需清理。')
        return 0
    if not apply:
        print(f'\n预演：{len(result["orphan"])} 个多余的 .lrc 将被移动到 {LRC_QUARANTINE}\\（不删除）。')
        print('加 --apply 才会真正移动。')
        return 0

    quarantine = root / LRC_QUARANTINE
    quarantine.mkdir(exist_ok=True)
    moved, kept = 0, []
    for path in result['orphan']:
        target = quarantine / path.name
        if target.exists():
            kept.append(path)
            continue
        shutil.move(str(path), str(target))
        moved += 1
    if kept:
        write_listing(quarantine / UNMOVED_LRC_TXT,
                      f'未能移动的 .lrc（{LRC_QUARANTINE} 里已有同名文件 / 移动失败）', kept)
    print(f'\n清理完成：移动 {moved} 个，未移动 {len(kept)} 个')
    print(f'  已移动到: {quarantine}（没有删除任何文件）')
    return 0


# ===== 自检 =====

def selftest() -> int:
    tmp = Path(tempfile.mkdtemp(prefix='media_tool_selftest_'))
    try:
        dup_dir = tmp / 'dup'
        dup_dir.mkdir()
        fixtures = {
            'a.flac': 'AAA', 'a (1).flac': 'AAA', 'a（2）.flac': 'AAA',   # 同名同内容 -> 删
            'b.lrc': 'BBB', 'b (1).lrc': 'BBBB',                        # 名字像但内容不同 -> 留
            'c (1).flac': 'CCC',                                        # 没有原文件 -> 留
            'd (Live).flac': 'DDD', 'd (Live) (1).flac': 'DDD',         # 嵌套括号 -> 删
        }
        for name, text in fixtures.items():
            (dup_dir / name).write_text(text, encoding='utf-8')
        groups = find_dups(sorted(dup_dir.iterdir()))
        deleted = sorted(dup.name for _, dups in groups for dup in dups)
        expected = sorted(['a (1).flac', 'a（2）.flac', 'd (Live) (1).flac'])
        if deleted != expected:
            raise AssertionError(f'dups 判定不符：{deleted} != {expected}')
        if len(groups) != 2:
            raise AssertionError(f'dups 分组数不符：{len(groups)} != 2')

        lrc_dir = tmp / 'lrc'
        lrc_dir.mkdir()
        for name in ('x.flac', 'x.lrc', 'y.flac', 'z.lrc'):
            (lrc_dir / name).write_text('data', encoding='utf-8')
        result = scan_lyrics(sorted(lrc_dir.iterdir()))
        if result['paired'] != 1 or [p.name for p in result['missing']] != ['y.flac'] \
                or [p.name for p in result['orphan']] != ['z.lrc']:
            raise AssertionError(f'lrc 判定不符：{result}')

        print('SelfTest OK（dups 3 个重复 / lrc 成对 1、缺 1、多 1）')
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='library_tool.py',
        description='media-player 媒体库维护工具：重复文件 / 歌词对照',
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', help='媒体库根目录；默认按格子铺配置解析')
    parser.add_argument('--selftest', action='store_true', help='临时目录造用例自检，不碰媒体库')
    sub = parser.add_subparsers(dest='command')

    dups = sub.add_parser('dups', help='清理「名字只多一对括号后缀」且内容相同的重复文件')
    dups.add_argument('--apply', action='store_true', help='真的删除（默认只预览）')
    dups.add_argument('--ignore-content', action='store_true', help='只比名字，不比大小与 MD5')

    lrc = sub.add_parser('lrc', help='歌词与音频对照，并把多余的 .lrc 移到 _多余lrc\\')
    lrc.add_argument('--apply', action='store_true', help='真的移动（默认只预览，且从不删除）')

    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    if not args.command:
        parser.print_help()
        return 1

    root = resolve_library(args.root)
    if args.command == 'dups':
        return cmd_dups(root['root'], args.apply, args.ignore_content)
    return cmd_lrc(root['root'], args.apply)


if __name__ == '__main__':
    _utf8_stdout()
    sys.exit(main())
