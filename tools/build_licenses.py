# -*- coding: utf-8 -*-
"""把仓库 licenses/{python,rust,wintun}/ 下的第三方许可原文聚合成单文件。

为什么需要它
------------
仓库里的 `licenses/python/`、`licenses/rust/` 与 `licenses/wintun/` 保留每份从上游原样复制
的许可文本，方便逐个 crate / 发行包审计与升级时 diff。但把它们全部原样打进发布包会得到
几百个散文件，而且 Apache-2.0、MIT 这类通用正文被重复复制了几十上百份。主流桌面应用的
做法是把发布包里分发的许可收口成一份去重后的聚合文件，同时保留仓库内原始目录作为审计
真相：

- 扫描 `licenses/python/**`、`licenses/rust/**`、`licenses/wintun/**` 下除各级 `README.md`
  外的全部许可文件；
- 按规范化正文（统一 `\\n` 换行、去掉每行行尾空白、去掉末尾多余空行）计算 SHA-256，
  正文完全相同的文件合并为一份唯一许可，编号 `L001`、`L002`……
- 生成确定性的 `licenses/THIRD_PARTY_LICENSES.txt`：前半是「索引」，按分类与组件目录排序列出
  每个组件对应的许可编号；后半是「许可原文」，每份唯一正文只输出一次，并标注代表路径与
  共用该正文的组件数量。

去重只消除重复副本，不改写正文内容；所有唯一正文（含 BoringSSL / OpenSSL / aws-lc、
IJG、libwebp 与 Wintun 等专有条款）都完整保留在输出里。

用法
----
    venv/Scripts/python tools/build_licenses.py           # 生成 licenses/THIRD_PARTY_LICENSES.txt
    venv/Scripts/python tools/build_licenses.py --check   # 只校验，不写文件（门禁用）
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LICENSES_DIR_NAME = 'licenses'
CATEGORIES = ('python', 'rust', 'wintun')
OUTPUT_NAME = 'THIRD_PARTY_LICENSES.txt'
OUTPUT_REL = f'{LICENSES_DIR_NAME}/{OUTPUT_NAME}'

for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, 'reconfigure', None)
    if callable(_reconfigure):
        _reconfigure(encoding='utf-8', errors='replace')


@dataclass(frozen=True)
class SourceLicense:
    """一个原始许可文件：所属分类/组件、组件内相对路径与规范化后的正文。"""

    category: str
    component: str
    file_rel: str
    rel_path: str
    normalized: str
    digest: str


@dataclass(frozen=True)
class UniqueLicense:
    """一份按规范化正文去重后的唯一许可。"""

    license_id: str
    text: str
    representative: str
    component_count: int


@dataclass(frozen=True)
class Bundle:
    """渲染结果与 --check 摘要需要的计数。"""

    content: str
    component_count: int
    raw_file_count: int
    unique_count: int


def normalize_license_text(raw: str) -> str:
    """规范化许可正文：统一换行、去掉每行行尾空白与末尾多余空行。

    只做空白规范化，不折叠正文内部空行、不改写大小写或措辞，从而保证按正文去重是
    无损的：每份唯一文本仍完整保留其版权声明与全部条款。
    """
    text = raw.replace('\r\n', '\n').replace('\r', '\n')
    lines = [line.rstrip() for line in text.split('\n')]
    while lines and not lines[-1]:
        lines.pop()
    return '\n'.join(lines)


def _component_label(category: str, component: str) -> str:
    """组件在索引里的展示名：直接放在分类根下的文件以分类名为组件名。"""
    return category if component == category else f'{category}/{component}'


def _iter_license_files(root: Path) -> list[tuple[str, str, str, Path, str]]:
    """列出待聚合的许可原文：（分类、组件名、组件内相对路径、绝对路径、仓库相对路径）。"""
    licenses_dir = root / LICENSES_DIR_NAME
    found: list[tuple[str, str, str, Path, str]] = []
    for category in CATEGORIES:
        category_dir = licenses_dir / category
        if not category_dir.is_dir():
            continue
        entries: list[tuple[str, Path]] = []
        for path in category_dir.rglob('*'):
            if path.is_file() and path.name.lower() != 'readme.md':
                entries.append((path.relative_to(category_dir).as_posix(), path))
        entries.sort(key=lambda item: item[0])
        for relative_name, path in entries:
            rel_to_category = Path(relative_name)
            parts = rel_to_category.parts
            if len(parts) == 1:
                component = category
                file_rel = parts[0]
            else:
                component = parts[0]
                file_rel = '/'.join(parts[1:])
            rel_path = path.relative_to(root).as_posix()
            found.append((category, component, file_rel, path, rel_path))
    return found


def collect_sources(root: Path) -> list[SourceLicense]:
    """扫描仓库中的原始许可文件并计算规范化正文的 SHA-256。"""
    sources: list[SourceLicense] = []
    for category, component, file_rel, path, rel_path in _iter_license_files(root):
        data = path.read_bytes()
        if data.startswith((b'\xff\xfe', b'\xfe\xff')):
            raw = data.decode('utf-16')
        else:
            try:
                raw = data.decode('utf-8-sig')
            except UnicodeDecodeError:
                # 极少数旧许可文件可能不是 UTF-8；按单字节映射兜底，避免整个生成失败。
                raw = data.decode('latin-1')
        normalized = normalize_license_text(raw)
        digest = hashlib.sha256(normalized.encode('utf-8')).hexdigest()
        sources.append(SourceLicense(category, component, file_rel, rel_path, normalized, digest))
    if not sources:
        raise SystemExit(
            f'在 {root.as_posix()} 下没有找到 licenses/{{python,rust,wintun}}/ 中的许可原文'
        )
    return sources


def _group_unique(sources: list[SourceLicense]) -> tuple[list[UniqueLicense], dict[str, str]]:
    """按正文摘要分组，给每组分配确定性的许可编号并选代表路径。"""
    groups: dict[str, list[SourceLicense]] = {}
    for source in sources:
        groups.setdefault(source.digest, []).append(source)

    # 编号按代表路径排序：遍历按分类/组件/文件路径排序，因此输出与文件系统顺序无关。
    ordered_groups = sorted(
        groups.values(),
        key=lambda group: min(source.rel_path for source in group),
    )
    unique: list[UniqueLicense] = []
    id_by_digest: dict[str, str] = {}
    for number, group in enumerate(ordered_groups, start=1):
        ordered_sources = sorted(group, key=lambda source: source.rel_path)
        license_id = f'L{number:03d}'
        representative = ordered_sources[0]
        component_count = len({(source.category, source.component) for source in group})
        unique.append(
            UniqueLicense(
                license_id=license_id,
                text=representative.normalized,
                representative=representative.rel_path,
                component_count=component_count,
            )
        )
        id_by_digest[representative.digest] = license_id
    return unique, id_by_digest


def _component_index(
    sources: list[SourceLicense],
    id_by_digest: dict[str, str],
) -> list[tuple[str, tuple[tuple[str, str], ...]]]:
    """按分类、组件目录名与组件内文件路径排序的索引条目。"""
    by_component: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for source in sources:
        license_id = id_by_digest[source.digest]
        key = (source.category, source.component)
        by_component.setdefault(key, []).append((license_id, source.file_rel))

    index: list[tuple[str, tuple[tuple[str, str], ...]]] = []
    for category, component in sorted(by_component):
        entries = sorted(by_component[(category, component)], key=lambda item: item[1])
        index.append((_component_label(category, component), tuple(entries)))
    return index


def _render(
    sources: list[SourceLicense],
    unique: list[UniqueLicense],
    component_index: list[tuple[str, tuple[tuple[str, str], ...]]],
) -> str:
    component_count = len(component_index)
    lines = [
        '格子铺（Cubby）第三方许可聚合文件',
        '====================================',
        '',
        '本文件由 tools/build_licenses.py 从仓库 licenses/{python,rust,wintun}/ 下的第三方',
        '许可原文无损去重生成，请勿手工编辑。每份唯一许可原文仅附一次，各组件与许可编号的',
        '对应关系见下面的「索引」，许可原文全文见「许可原文」。',
        '新增或修改 licenses/** 后运行 venv/Scripts/python tools/build_licenses.py 重新生成。',
        '',
        f'统计：{component_count} 个组件，{len(sources)} 份原始许可文件 -> '
        f'{len(unique)} 份唯一许可正文。',
        '',
        '## 索引 / Component Index',
        '',
    ]

    current_category: str | None = None
    for label, entries in component_index:
        category = label.split('/', 1)[0]
        if category != current_category:
            if current_category is not None:
                lines.append('')
            lines.append(f'### {category}')
            lines.append('')
            current_category = category
        files = ', '.join(f'[{license_id}] {file_rel}' for license_id, file_rel in entries)
        lines.append(f'{label}: {files}')

    lines += ['', '## 许可原文 / License Texts', '']
    for position, entry in enumerate(unique):
        if position:
            lines += ['---', '']
        lines.append(f'### [{entry.license_id}]')
        lines.append('')
        lines.append(f'代表路径：{entry.representative}')
        lines.append(f'共用组件数：{entry.component_count}')
        lines.append('')
        lines.append(entry.text)
        lines.append('')
    return '\n'.join(lines).rstrip('\n') + '\n'


def build_bundle(root: Path | None = None) -> Bundle:
    """扫描 `root` 下的原始许可并生成聚合文件内容。"""
    base = PROJECT_ROOT if root is None else Path(root).resolve()
    sources = collect_sources(base)
    unique, id_by_digest = _group_unique(sources)
    index = _component_index(sources, id_by_digest)
    content = _render(sources, unique, index)
    return Bundle(
        content=content,
        component_count=len(index),
        raw_file_count=len(sources),
        unique_count=len(unique),
    )


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description='生成去重聚合的第三方许可单文件')
    parser.add_argument('--check', action='store_true', help='只校验不写文件（门禁用）')
    args = parser.parse_args(argv)

    base = PROJECT_ROOT if root is None else Path(root).resolve()
    try:
        bundle = build_bundle(base)
    except SystemExit as error:
        print(f'[error] {error}', file=sys.stderr)
        return 1

    output = base / LICENSES_DIR_NAME / OUTPUT_NAME
    if args.check:
        if not output.is_file():
            print(
                f'[error] 缺少 {OUTPUT_REL}：运行 venv/Scripts/python tools/build_licenses.py 生成',
                file=sys.stderr,
            )
            return 1
        current = output.read_bytes()
        expected = bundle.content.encode('utf-8')
        if current != expected:
            print(
                f'[error] {OUTPUT_REL} 与 licenses/ 下的许可原文不一致'
                f'（现有 {len(current)} 字节，期望 {len(expected)} 字节）',
                file=sys.stderr,
            )
            print('        运行 venv/Scripts/python tools/build_licenses.py 重新生成', file=sys.stderr)
            return 1
        print(
            f'licenses: OK（{bundle.component_count} 个组件，{bundle.raw_file_count} 份原始文件'
            f' -> {bundle.unique_count} 份唯一许可正文，{len(current)} 字节）'
        )
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(bundle.content.encode('utf-8'))
    size = len(bundle.content.encode('utf-8'))
    print(
        f'licenses: 已生成 {OUTPUT_REL}（{bundle.component_count} 个组件，'
        f'{bundle.raw_file_count} 份原始文件 -> {bundle.unique_count} 份唯一许可正文，'
        f'{size} 字节）'
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
