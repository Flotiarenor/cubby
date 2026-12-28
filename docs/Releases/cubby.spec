# -*- mode: python ; coding: utf-8 -*-
"""Cubby PyInstaller spec（Windows）

策略：--onedir（目录模式）+ 隐藏导入声明 + 可选 UPX，最后用 7z/zip 打包为便携压缩包。
收集规则见同目录 spec_common.py（两个平台共用一份，避免规则漂移）。
"""

import sys
from pathlib import Path

# spec 目录（docs/Releases）加入 sys.path，才能 import 同目录的 spec_common
_SPEC_DIR = Path(SPECPATH).resolve()
if str(_SPEC_DIR) not in sys.path:
    sys.path.insert(0, str(_SPEC_DIR))

from spec_common import (
    HIDDEN_IMPORTS,
    collect_data_files,
    project_root,
    web_only_launchers,
    windows_version_info,
)

PROJECT_ROOT = project_root(SPECPATH)
DIST_DIR = PROJECT_ROOT / 'docs' / 'Releases'
BUILD_DIR = PROJECT_ROOT / '.build'
# 资源管理器"属性 → 详细信息"里的文件说明、文件版本、产品名称、产品版本与语言。
# 版本号从 pyproject.toml 读取（唯一来源），文件生成在 .build/ 下，不入库。
VERSION_INFO_FILE = windows_version_info(PROJECT_ROOT)

# 完全用不到的模块（留空：目前没有可靠证据表明能安全排除谁）
EXCLUDES = []

a = Analysis(
    [str(PROJECT_ROOT / 'main.py')],
    pathex=[],
    binaries=[],
    # 通用收集规则（前端 + 插件 + 原生内核 + 许可文件）之外，再把本平台的「只跑 HTTP 服务」
    # 启动器放到可执行文件同目录
    datas=[*collect_data_files(PROJECT_ROOT), *web_only_launchers()],
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    excludes=EXCLUDES,
    runtime_hooks=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,              # 只包含启动脚本
    [],
    [],
    # onedir 模式：依赖与数据由 COLLECT 放到目录里，可执行文件不再内嵌 PKG。
    exclude_binaries=True,
    name='Cubby',
    # 可执行文件的图标：不设时是 PyInstaller 的默认图标——任务栏、标题栏、Alt+Tab
    # 与资源管理器里看到的都会是它。这个文件由 tools/build_brand.py 生成。
    icon=str(PROJECT_ROOT / 'res' / 'brand' / 'cubby-blue.ico'),
    # Windows 版本资源（VS_VERSION_INFO）：不设时属性页的"文件说明/文件版本/产品名称/
    # 产品版本/语言"整片空白。
    version=str(VERSION_INFO_FILE),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=['python*.dll', '*.pyd'],  # 不 UPX Python DLL/PYD
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    contents_directory='',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,            # 关键：不剥离 python312.dll 等二进制
    upx=True,
    upx_exclude=['python*.dll', '*.pyd'],
    name='Cubby',
)
