"""校验 PyInstaller spec 的数据收集规则（无需真正运行 PyInstaller）。

背景：两份 spec 曾经各自内联 `collect_data_files()`，并且用
`if frontend_dist.exists():` 静默跳过前端产物 —— 干净 clone 上打包会产出一个
打开白屏的 exe，而构建日志全绿。现在规则抽到 docs/Releases/spec_common.py，
本脚本把"该失败的必须失败、该带的必须带"固化成断言，作为 CI 门禁。

运行：
    python tools/check_packaging.py
退出码 0 = 通过，1 = 失败。
"""

from __future__ import annotations

import ast
import importlib.util
import re
import shutil
import sys
import tempfile
from importlib.metadata import packages_distributions
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = PROJECT_ROOT / 'docs' / 'Releases'

for _stream in (sys.stdout, sys.stderr):
    # reconfigure 在 Python 3.7+ 的 TextIOWrapper 上存在，但静态类型 TextIO 未声明；
    # 用 getattr 取值而不是 hasattr+直接调用，既避开类型报错也保持同一语义。
    _reconfigure = getattr(_stream, 'reconfigure', None)
    if callable(_reconfigure):
        _reconfigure(encoding='utf-8', errors='replace')

# 两份 spec 的当前文件名。仓库里已没有旧名，这里只登记新名：check_specs_exist
# 对缺失文件直接判失败，spec 文件名再变时必须同步，否则门禁必红。
SPECS = ['cubby.spec', 'cubby-linux.spec']

# 打包时必须带上的关键路径（相对项目根）。平台相关的原生二进制与许可文件不在这里
# 写死：由 spec_common 的 artifact_required_paths() / native_kernel_relative_path() /
# license_artifact_paths() 等动态给出，门禁与构建共用同一份契约。
REQUIRED_PAYLOAD = [
    'shell/frontend/dist/index.html',
    'plugins/media-player/manifest.json',
    'plugins/media-player/backend/main.py',
    'shell/backend/file_server.py',
    # res/ 不被 Vite 处理，只由 file_server 的 /res/* 路由发布，必须单独收集；
    # 漏了它冻结后所有图标 404（界面只剩文字），而构建日志全绿。
    'res/icons/icons.svg',
]

# 绝不能进包的东西
FORBIDDEN_FRAGMENTS = [
    '__pycache__',
    '.pyc',
    '/.git/',
    '/node_modules/',
    '/data/',
    '/.config/',
]


def _spec_common():
    """按文件路径加载 docs/Releases/spec_common.py。

    `docs/Releases` 是构建暂存目录，不是源码树的一部分（`pyrightconfig.json` 的
    extraPaths 不再包含它）。用文件路径显式加载，让"目录语义"单一：spec_common 是
    构建脚本的共享模块，靠路径找到，不靠"某个目录恰好也是源码根"。
    """
    path = SPEC_DIR / 'spec_common.py'
    spec = importlib.util.spec_from_file_location('spec_common', path)
    if spec is None or spec.loader is None:
        raise ImportError(f'无法为 {path} 创建加载器')
    module = importlib.util.module_from_spec(spec)
    sys.modules['spec_common'] = module
    spec.loader.exec_module(module)
    return module


def _fail(errors: list, msg: str) -> None:
    errors.append(msg)


def check_specs_exist(errors: list) -> None:
    for name in SPECS:
        if not (SPEC_DIR / name).is_file():
            _fail(errors, f'缺少 spec 文件: docs/Releases/{name}')


def check_specs_parse_and_share_rules(errors: list) -> None:
    """spec 必须是合法 Python，且都从 spec_common 导入收集规则（不各自内联）。"""
    for name in SPECS:
        path = SPEC_DIR / name
        if not path.is_file():
            continue
        source = path.read_text(encoding='utf-8')
        try:
            tree = ast.parse(source)
        except SyntaxError as e:
            _fail(errors, f'{name} 语法错误: {e}')
            continue
        if 'from spec_common import' not in source:
            _fail(errors, f'{name} 未从 spec_common 导入共享规则（规则会漂移）')
            continue
        if 'def collect_data_files' in source:
            _fail(errors, f'{name} 内联了 collect_data_files（应使用 spec_common）')
        # 前端产物缺失必须让构建失败，而不是静默跳过
        if 'frontend_dist.exists()' in source:
            _fail(errors, f'{name} 仍在静默跳过缺失的前端产物（会产出无 UI 的包）')

        # 静态校验 spec 引用的名字确实存在于 spec_common（防止改名后 spec 静默失效）
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == 'spec_common':
                imported |= {alias.name for alias in node.names}
        if not imported:
            _fail(errors, f'{name} 的 spec_common 导入为空')
        try:
            spec_module = _spec_common()
        except Exception as e:
            _fail(errors, f'无法导入 spec_common: {e}')
            continue
        for nm in sorted(imported):
            if not hasattr(spec_module, nm):
                _fail(errors, f'{name} 从 spec_common 导入了不存在的名字: {nm}')

        # spec 必须真的把收集结果用上：datas 里既有 collect_data_files(...)，
        # 也有本平台的 web-only 启动器（少了它发布包里就没有"只跑 HTTP 服务"的入口）
        datas_value = next(
            (node.value for node in ast.walk(tree)
             if isinstance(node, ast.keyword) and node.arg == 'datas'),
            None,
        )
        if datas_value is None:
            _fail(errors, f'{name} 的 Analysis 没有 datas')
        elif not _contains_call(datas_value, 'collect_data_files'):
            _fail(errors, f'{name} 未把 collect_data_files() 作为 Analysis 的 datas')
        elif not _contains_call(datas_value, 'web_only_launchers'):
            _fail(errors, f'{name} 的 datas 没有加 web_only_launchers()'
                          f'（发布包里会缺"只跑 HTTP 服务"的启动器）')


def _copy_minimal_project(dest: Path, kernel_rel: str | None = None,
                          image_rel: str | None = None,
                          mesh_agent_rel: str | None = None,
                          netd_rel: str | None = None,
                          wintun_rel: str | None = None) -> None:
    """造一个"最小可用"的项目树：前端 + 插件 + 原生二进制 + 许可 + 若干噪声文件。

    `kernel_rel` 等缺省取 spec_common 按当前平台键给出的产物路径；测试助手与收集规则
    共用同一份平台键实现，不写死某个平台的路径。`wintun_rel` 在非 Windows 上为 None，
    此时不造该文件。
    """
    spec_module = _spec_common()
    (dest / 'shell' / 'frontend' / 'dist' / 'assets').mkdir(parents=True)
    (dest / 'shell' / 'frontend' / 'dist' / 'index.html').write_text('<html></html>', encoding='utf-8')
    (dest / 'shell' / 'frontend' / 'dist' / 'assets' / 'app.js').write_text('// js', encoding='utf-8')

    plugin = dest / 'plugins' / 'demo' / 'backend'
    plugin.mkdir(parents=True)
    (dest / 'plugins' / 'demo' / 'manifest.json').write_text('{}', encoding='utf-8')
    (plugin / 'main.py').write_text('# demo', encoding='utf-8')

    # 仓库级共享资源（不被 Vite 处理，必须由 spec 单独收集）
    (dest / 'res' / 'icons').mkdir(parents=True)
    (dest / 'res' / 'icons' / 'icons.svg').write_text('<svg></svg>', encoding='utf-8')

    # 当前平台的原生内核产物（门禁不跑真实构建，只验证收集规则）
    if kernel_rel is None:
        kernel_rel = str(spec_module.native_kernel_relative_path())
    kernel_path = dest / kernel_rel
    kernel_path.parent.mkdir(parents=True, exist_ok=True)
    kernel_path.write_bytes(b'fake-kernel')
    try:
        kernel_path.chmod(0o755)
    except OSError:
        pass
    if image_rel is None:
        image_rel = str(spec_module.native_image_library_relative_path())
    image_path = dest / image_rel
    image_path.parent.mkdir(parents=True, exist_ok=True)
    image_path.write_bytes(b'fake-image-library')
    if mesh_agent_rel is None:
        mesh_agent_rel = str(spec_module.native_mesh_agent_relative_path())
    mesh_agent_path = dest / mesh_agent_rel
    mesh_agent_path.parent.mkdir(parents=True, exist_ok=True)
    mesh_agent_path.write_bytes(b'fake-mesh-agent')
    try:
        mesh_agent_path.chmod(0o755)
    except OSError:
        pass
    if netd_rel is None:
        netd_rel = str(spec_module.native_netd_relative_path())
    netd_path = dest / netd_rel
    netd_path.parent.mkdir(parents=True, exist_ok=True)
    netd_path.write_bytes(b'fake-netd')
    try:
        netd_path.chmod(0o755)
    except OSError:
        pass
    if wintun_rel is None:
        resolved_wintun = spec_module.native_wintun_relative_path()
        wintun_rel = None if resolved_wintun is None else str(resolved_wintun)
    if wintun_rel is not None:
        wintun_path = dest / wintun_rel
        wintun_path.parent.mkdir(parents=True, exist_ok=True)
        wintun_path.write_bytes(b'fake-wintun-dll')

    # 构建输出树与其它平台键：都不能进包（造出来供收集结果反证）
    target_decoy = dest / 'native' / 'target' / 'release' / 'cubby-kernel.exe'
    target_decoy.parent.mkdir(parents=True, exist_ok=True)
    target_decoy.write_bytes(b'fake-target')
    net_target_decoy = dest / 'native' / 'net' / 'target' / 'release' / 'cubby-mesh-agent'
    net_target_decoy.parent.mkdir(parents=True, exist_ok=True)
    net_target_decoy.write_bytes(b'fake-net-target')
    other_key_decoy = dest / 'native' / 'bin' / 'other-key' / 'cubby-kernel'
    other_key_decoy.parent.mkdir(parents=True, exist_ok=True)
    other_key_decoy.write_bytes(b'fake-other')
    other_net_decoy = dest / 'native' / 'bin' / 'other-key' / 'cubby-mesh-agent'
    other_net_decoy.write_bytes(b'fake-other-net')

    # 许可声明与聚合许可：发布包 licenses/ 只收 4 个文件；仓库原始许可目录仍保留作为
    # 审计真相，但不再随发布包分发（这里放上散文件诱饵，验证收集规则不会把它们带走）。
    (dest / 'THIRD_PARTY_NOTICES.md').write_text('# 第三方作品声明\n', encoding='utf-8')
    (dest / 'LICENSE').write_text('Apache License 2.0\n', encoding='utf-8')
    (dest / 'NOTICE').write_text('# 版权声明\n', encoding='utf-8')
    (dest / 'licenses').mkdir(parents=True)
    (dest / 'licenses' / 'THIRD_PARTY_LICENSES.txt').write_text(
        '# 聚合的第三方许可全文\n', encoding='utf-8',
    )
    (dest / 'licenses' / 'README.md').write_text('# licenses\n', encoding='utf-8')
    python_license = dest / 'licenses' / 'python' / 'demo-1.0'
    python_license.mkdir(parents=True)
    (python_license / 'LICENSE').write_text('MIT\n', encoding='utf-8')
    rust_license = dest / 'licenses' / 'rust' / 'demo-0.1'
    rust_license.mkdir(parents=True)
    (rust_license / 'LICENSE-MIT').write_text('MIT\n', encoding='utf-8')
    wintun_license = dest / 'licenses' / 'wintun'
    wintun_license.mkdir(parents=True)
    (wintun_license / 'LICENSE.txt').write_text('Wintun\n', encoding='utf-8')

    # 噪声：缓存目录与字节码不应进包
    cache = plugin / '__pycache__'
    cache.mkdir()
    (cache / 'main.cpython-315.pyc').write_bytes(b'\x00\x01')

    # 用户数据不应进包
    (dest / 'data').mkdir()
    (dest / 'data' / 'secret.json').write_text('{}', encoding='utf-8')
    (dest / '.config').mkdir()
    (dest / '.config' / 'auth_token.txt').write_text('tok', encoding='utf-8')

    # 隐藏文件不应进包
    (dest / 'plugins' / 'demo' / '.DS_Store').write_bytes(b'\x00')


def _artifact_rels(datas: list, root: Path) -> dict[str, str]:
    """把 PyInstaller datas 映射成 {产物内相对路径: 目标目录}（POSIX，相对产物根）。"""
    root_resolved = root.resolve()
    artifacts: dict[str, str] = {}
    for src, dest in datas:
        rel = Path(str(src)).resolve().relative_to(root_resolved).as_posix()
        target = str(dest).replace('\\', '/').strip('/')
        name = Path(rel).name
        artifact = f'{target}/{name}' if target not in ('', '.') else name
        artifacts[artifact] = target
    return artifacts


def check_collect_data_files(errors: list) -> None:
    try:
        spec_module = _spec_common()
    except Exception as e:  # pragma: no cover - 导入失败就是硬错误
        _fail(errors, f'无法导入 spec_common: {e}')
        return
    collect_data_files = spec_module.collect_data_files
    try:
        kernel_rel = spec_module.native_kernel_relative_path()
        image_rel = spec_module.native_image_library_relative_path()
        mesh_agent_rel = str(spec_module.native_mesh_agent_relative_path())
        netd_rel = str(spec_module.native_netd_relative_path())
        wintun_raw = spec_module.native_wintun_relative_path()
        wintun_rel = None if wintun_raw is None else str(wintun_raw)
    except Exception as e:
        _fail(errors, f'取不到当前平台的原生二进制相对路径: {e}')
        return

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _copy_minimal_project(root, kernel_rel, image_rel, mesh_agent_rel, netd_rel, wintun_rel)

        try:
            datas = collect_data_files(root)
        except SystemExit as e:
            _fail(errors, f'collect_data_files 在合法项目上失败: {e}')
            return

        sources = {Path(src).resolve().as_posix() for src, _ in datas}
        root_resolved = root.resolve()
        rels = {Path(src).resolve().relative_to(root_resolved).as_posix() for src, _ in datas}
        artifacts = _artifact_rels(datas, root)

        for required in REQUIRED_PAYLOAD:
            probe = (root / required).resolve()
            if not probe.is_file():
                continue  # 最小工程里没有这个文件，跳过
            if probe.as_posix() not in sources:
                _fail(errors, f'未收集必需文件: {required}')

        if 'shell/frontend/dist/index.html' not in rels:
            _fail(errors, '前端 index.html 未被收集')
        if 'plugins/demo/backend/main.py' not in rels:
            _fail(errors, '插件 backend 未被收集')

        # 平台相关契约（原生内核 + 许可）来自 spec_common 的纯函数，不在门禁里另写列表
        try:
            artifact_required = spec_module.artifact_required_paths(root)
        except Exception as e:
            _fail(errors, f'取不到 spec_common.artifact_required_paths: {e}')
            artifact_required = []
        for artifact in artifact_required:
            if artifact not in artifacts:
                _fail(errors, f'未收集 spec_common 契约要求的产物文件: {artifact}')

        native_target = Path(kernel_rel).parent.as_posix()
        if artifacts.get(kernel_rel) != native_target:
            _fail(errors, f'原生内核目标目录不对: {kernel_rel} -> {artifacts.get(kernel_rel)}'
                          f'（应落在 {native_target}）')
        if artifacts.get(image_rel) != Path(image_rel).parent.as_posix():
            _fail(errors, f'进程内图像库目标目录不对: {image_rel} -> {artifacts.get(image_rel)}'
                          f'（应落在 {Path(image_rel).parent.as_posix()}，与内核同目录）')
        for rel, label in ((mesh_agent_rel, '网络伴生进程'), (netd_rel, '网络守护进程')):
            if artifacts.get(rel) != Path(rel).parent.as_posix():
                _fail(errors, f'{label}目标目录不对: {rel} -> {artifacts.get(rel)}'
                              f'（应落在 {Path(rel).parent.as_posix()}，与内核同目录）')
        if wintun_rel is not None and artifacts.get(wintun_rel) != Path(wintun_rel).parent.as_posix():
            _fail(errors, f'wintun.dll 目标目录不对: {wintun_rel} -> {artifacts.get(wintun_rel)}'
                          f'（应落在 {Path(wintun_rel).parent.as_posix()}，与内核同目录）')
        notices_artifact = 'licenses/THIRD_PARTY_NOTICES.md'
        if artifacts.get(notices_artifact) != 'licenses':
            _fail(errors, f'THIRD_PARTY_NOTICES.md 应收集到产物 {notices_artifact}')
        project_license = 'licenses/LICENSE'
        if artifacts.get(project_license) != 'licenses':
            _fail(errors, f'项目 LICENSE 应收集到产物 {project_license}')
        project_notice = 'licenses/NOTICE'
        if artifacts.get(project_notice) != 'licenses':
            _fail(errors, f'项目 NOTICE 应收集到产物 {project_notice}')
        aggregate_license = 'licenses/THIRD_PARTY_LICENSES.txt'
        if artifacts.get(aggregate_license) != 'licenses':
            _fail(errors, f'第三方许可聚合文件应收集到产物 {aggregate_license}')
        expected_license_artifacts = set(spec_module.license_artifact_paths(root))
        collected_license_artifacts = {
            rel for rel in artifacts if rel.startswith('licenses/')
        }
        if collected_license_artifacts != expected_license_artifacts:
            missing = sorted(expected_license_artifacts - collected_license_artifacts)
            extra = sorted(collected_license_artifacts - expected_license_artifacts)
            _fail(errors, f'产物 licenses/ 只能收集契约要求的 4 个文件：'
                          f'缺少 {missing}，多收 {extra}')
        scattered_licenses = sorted(
            rel for rel in artifacts
            if rel.startswith(('licenses/python/', 'licenses/rust/', 'licenses/wintun/'))
        )
        if scattered_licenses:
            _fail(errors, f'licenses/ 下的零散许可文件不能再进发布包: {scattered_licenses[:3]}')

        leaked_target = sorted(rel for rel in artifacts if rel.startswith('native/target/'))
        if leaked_target:
            _fail(errors, f'native/target/ 不该进包: {leaked_target[:3]}')
        leaked_net_target = sorted(rel for rel in artifacts if rel.startswith('native/net/target/'))
        if leaked_net_target:
            _fail(errors, f'native/net/target/ 不该进包: {leaked_net_target[:3]}')
        allowed_bins = {kernel_rel, image_rel, mesh_agent_rel, netd_rel}
        if wintun_rel is not None:
            allowed_bins.add(wintun_rel)
        extra_bins = sorted(rel for rel in artifacts
                            if rel.startswith('native/bin/') and rel not in allowed_bins)
        if extra_bins:
            _fail(errors, f'只有当前平台的原生二进制能进包，多收了: {extra_bins[:3]}')

        for rel in rels:
            for bad in FORBIDDEN_FRAGMENTS:
                if bad in rel:
                    _fail(errors, f'不该进包的文件被收集: {rel}')

        # 目标目录必须保持相对结构（plugins/demo/backend 而不是全部平铺到根）
        # PyInstaller 的 dest 是本地路径风格，统一成 / 再比较
        targets = {str(target).replace('\\', '/') for _, target in datas}
        if not any(t.endswith('plugins/demo/backend') for t in targets):
            _fail(errors, f'插件目标目录结构不对: {sorted(targets)[:5]}')

    # 负例各自独立构造最小树：每棵树只缺对应一项，其余（含内核与许可）齐全，
    # 并断言异常文本指向对应缺失项 —— 否则某个负例可能因别的东西先失败而语义变松。
    negative_cases = [
        ('shell/frontend/dist/index.html', 'file', '前端', '缺前端产物'),
        ('plugins', 'dir', '插件', '缺插件目录'),
        (kernel_rel, 'file', '原生内核', '缺原生内核'),
        (image_rel, 'file', '图像库', '缺图像库'),
        (mesh_agent_rel, 'file', 'cubby-mesh-agent', '缺网络伴生进程'),
        (netd_rel, 'file', 'cubby-netd', '缺网络守护进程'),
        ('THIRD_PARTY_NOTICES.md', 'file', '许可声明', '缺许可声明'),
        ('LICENSE', 'file', '项目许可正文', '缺项目许可正文'),
        ('NOTICE', 'file', '项目版权声明', '缺项目版权声明'),
        ('licenses/THIRD_PARTY_LICENSES.txt', 'file', '聚合', '缺第三方许可聚合文件'),
        ('licenses/THIRD_PARTY_LICENSES.txt', 'empty', '为空', '第三方许可聚合文件为空'),
    ]
    if wintun_rel is not None:
        negative_cases.append((wintun_rel, 'file', 'wintun.dll', '缺 wintun.dll'))
    for rel, kind, keyword, label in negative_cases:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_minimal_project(root, kernel_rel, image_rel, mesh_agent_rel, netd_rel, wintun_rel)
            victim = root / rel
            if kind == 'dir':
                shutil.rmtree(victim)
            elif kind == 'empty':
                victim.write_bytes(b'')
            else:
                victim.unlink()
            try:
                collect_data_files(root)
            except SystemExit as e:
                if keyword not in str(e):
                    _fail(errors, f'{label}时 collect_data_files 的报错没有指向 {keyword!r}: {e}')
            else:
                _fail(errors, f'{label}时 collect_data_files 没有失败（构建会静默产出有问题的包）')


# ── HIDDEN_IMPORTS 覆盖检查 ─────────────────────────────────────────
# 背景（真实事故，v1.2.0 前）：image-viewer 与 media-player 在运行时 import
# shell.backend.tasks / shell.backend.thumb_cache，但这两个模块没写进
# HIDDEN_IMPORTS。插件后端是 importlib 动态加载的，PyInstaller 的静态分析看不到
# 它们的 import —— 冻结后的包里没有这两个模块，用户装完只剩"漫画/小说"两个插件，
# 图片浏览与媒体播放器整个不出现，而构建日志全绿。同一类坑还有：HIDDEN_IMPORTS
# 里写了某个包，但 requirements.txt 没声明 → 干净环境里装不出来，PyInstaller 只会
# 打一条 warning 然后跳过（chardet 就是这样）。
#
# 口径（与 tests/test_no_print_in_runtime.py 的运行期范围一致）：
#   - 只扫运行期会被加载的插件文件：plugins/<name>/tool/** 是交互式伴侣脚本，
#     随包分发（collect_data_files 照常收集）但不参与这里的运行期依赖判定；
#   - 插件后端写完整点分 import（from shell.backend.<module> import ...），并在
#     try/except ImportError 中回退旧路径；from shell.backend import <name> 会被
#     展开成 shell.backend.<name> 再判定，from shell.backend import * 无法得到确定
#     模块名，出现即报错；
#   - HIDDEN_IMPORTS 只登记运行期 import。
_STDLIB = set(sys.stdlib_module_names)
_NON_THIRD_PARTY_TOP = {'plugins', 'tools', 'tests', 'main'}


def _declared_distributions() -> set:
    """requirements.txt 里声明的发行包名（小写、下划线归一为连字符）。"""
    declared = set()
    for line in (PROJECT_ROOT / 'requirements.txt').read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        m = re.match(r'^([A-Za-z0-9_.\-]+)', line)
        if m:
            declared.add(m.group(1).lower().replace('_', '-'))
    return declared


def _runtime_plugin_files(plugin_dir: Path) -> list[Path]:
    """插件里运行期会被加载的 Python 文件：`plugins/<name>/tool/**` 是伴侣脚本，跳过。

    伴侣命令行工具的交互提示就是产品本身，它不在插件后端的运行期加载链里，
    因此不参与运行期依赖判定（collect_data_files 仍照常把它随包分发）。
    """
    files: list[Path] = []
    for py in sorted(plugin_dir.rglob('*.py')):
        rel = py.relative_to(plugin_dir)
        if rel.parts and rel.parts[0] == 'tool':
            continue
        files.append(py)
    return files


def _plugin_imports(plugins_dir: Path | None = None) -> tuple[dict, list[str]]:
    """返回（{被 import 的模块全名: 出现位置}, [扫描期错误]），已滤掉插件自己的本地模块。

    `plugins_dir` 可传入（默认仓库 plugins/）：纯函数只按传入目录扫描，用例因此能用
    临时插件树构造正反例。只扫运行期会被加载的文件（见 _runtime_plugin_files）。

    import 形态：
      - `import shell.backend.media_kernel` 与 `from shell.backend.media_kernel import ...`
        都记录完整模块名 `shell.backend.media_kernel`；
      - `from shell.backend import <name>` 按每个 alias 展开成 `shell.backend.<name>`；
      - `from shell.backend import *` 得不到确定模块名，作为扫描错误返回。

    标准库**不**在这里滤掉：插件源码是作为数据文件随包分发的，PyInstaller 的静态
    分析看不到它们，因此"插件用到的标准库子模块到底进没进包"必须单独判
    （见 check_hidden_imports 的第三条规则）。
    """
    found: dict = {}
    scan_errors: list[str] = []
    plugins_dir = PROJECT_ROOT / 'plugins' if plugins_dir is None else plugins_dir
    if not plugins_dir.is_dir():
        return found, scan_errors
    base = plugins_dir.parent
    for plugin_dir in sorted(p for p in plugins_dir.iterdir() if p.is_dir()):
        local = {p.stem for p in plugin_dir.rglob('*.py')}
        local |= {p.name for p in plugin_dir.rglob('*') if p.is_dir()}
        for py in _runtime_plugin_files(plugin_dir):
            try:
                tree = ast.parse(py.read_text(encoding='utf-8'))
            except (SyntaxError, UnicodeDecodeError):
                continue
            rel = py.relative_to(base)
            for node in ast.walk(tree):
                names: list[str] = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if node.module == 'shell.backend':
                        for alias in node.names:
                            if alias.name == '*':
                                scan_errors.append(
                                    f'{rel} 使用 `from shell.backend import *`：星号导入没有确定的模块名，'
                                    f'无法登记到 HIDDEN_IMPORTS（改用完整点分 import）'
                                )
                            else:
                                names.append(f'shell.backend.{alias.name}')
                    else:
                        names = [node.module]
                for full in names:
                    top = full.split('.')[0]
                    if top in local or top in _NON_THIRD_PARTY_TOP:
                        continue
                    found.setdefault(full, rel)
    return found, scan_errors


def _always_importable(mod: str) -> bool:
    """模块是否由解释器自身提供（内建 / frozen）：这类恒可 import，无需收集。

    判据用 find_spec 的 origin：`sys`/`errno` 是 built-in，`os`/`io`/`importlib.util`
    在冻结产物里是 frozen —— 都会以 'built-in' / 'frozen' 作为 origin，而不是 .py 路径。
    """
    if mod.split('.')[0] in sys.builtin_module_names:
        return True
    try:
        spec = importlib.util.find_spec(mod)
    except (ImportError, ValueError):
        return False
    return spec is not None and spec.origin in ('built-in', 'frozen')


def check_hidden_imports(errors: list, plugins_dir: Path | None = None,
                         hidden_imports: list[str] | None = None) -> None:
    """插件运行期用到的模块必须在 HIDDEN_IMPORTS 里，且提供它的包必须在 requirements.txt 里。

    `plugins_dir` 与 `hidden_imports` 可注入：用例用临时插件树与自选的登记表验证判定，
    默认读仓库 plugins/ 与 spec_common.HIDDEN_IMPORTS。
    """
    HIDDEN_IMPORTS = _spec_common().HIDDEN_IMPORTS if hidden_imports is None else hidden_imports

    hidden = set(HIDDEN_IMPORTS)
    hidden_top = {h.split('.')[0] for h in hidden}
    imports, scan_errors = _plugin_imports(plugins_dir)
    errors.extend(scan_errors)

    for mod, where in sorted(imports.items()):
        if not mod.startswith('shell.backend.'):
            continue
        if mod not in hidden:
            _fail(errors, f'{where} 导入了 {mod}，但 spec_common.HIDDEN_IMPORTS 里没有它'
                          f'（冻结后该插件会 ModuleNotFoundError，整个插件不加载）')

    for mod, where in sorted(imports.items()):
        if mod.startswith('shell.'):
            continue
        if mod.split('.')[0] in _STDLIB:
            continue
        if mod.split('.')[0] not in hidden_top:
            _fail(errors, f'{where} 导入了第三方模块 {mod}，但 HIDDEN_IMPORTS 里没有它'
                          f'（插件是动态加载的，静态分析看不到，冻结后 import 会失败）')

    # 标准库子模块：父包进了包 ≠ 子模块进了包。真实事故（v1.3.0 前）：
    # document-reader 的 documents.py 里 `from html.parser import HTMLParser`，
    # HIDDEN_IMPORTS 没有这条，冻结产物里该插件整个不加载
    # （No module named 'html.parser'）—— 而 ruff / 单测 / 构建 / check_build_tree
    # 全部通过，因为主程序的 import 图里根本没有 html.parser。
    # 只判"带点的标准库模块"：顶层标准库模块（os / re / json…）由主程序图带入，
    # 且数量大、逐个声明没有意义。**顶层标准库与第三方子模块这一层仍未覆盖**：
    # 它们同样只靠"恰好被主程序图带进来"活着，要真正兜住需要按产物判定
    # （解析产物 PYZ + base_library.zip + 落地的 C 扩展，逐模块核对插件用到的
    # import 是否都在里面），属独立的后续改动。
    for mod, where in sorted(imports.items()):
        if mod.split('.')[0] not in _STDLIB or '.' not in mod:
            continue
        if _always_importable(mod):
            continue
        if mod not in hidden:
            _fail(errors, f'{where} 导入了标准库子模块 {mod}，但 spec_common.HIDDEN_IMPORTS '
                          f'里没有它（冻结后该插件会 ModuleNotFoundError，整个插件不加载）')

    declared = _declared_distributions()
    provided = packages_distributions()
    for mod in sorted({m.split('.')[0] for m in imports} | {h.split('.')[0] for h in hidden}):
        if mod in _STDLIB:
            continue
        dists = [d.lower().replace('_', '-') for d in provided.get(mod, [])]
        if not dists:
            continue  # 本地模块 / 命名空间包：无从判断归属，交给上面的两条规则
        if not (set(dists) & declared):
            _fail(errors, f'{mod}（由 {dists[0]} 提供）没有被 requirements.txt 声明：'
                          f'干净环境里装不出来，PyInstaller 只会打 warning 然后跳过这个 hidden import')


# ── Linux 桌面窗口的打包规则 ────────────────────────────────────────
# 背景：Linux 产物要能开 GTK 窗口，必须把 Python 绑定 gi 冻结进去；而 GTK /
# WebKitGTK / glib / girepository 一律由系统提供。PyInstaller 的 gi 钩子一旦被
# gi.repository.Gtk 之类的节点触发，就会按 typelib 里的 shared-library 收集
# libgtk-3 / libwebkit2gtk 与整条依赖链（pango / harfbuzz / X11 …），还会把构建
# 容器里的 typelib 一起打进产物 —— 既越过"只带绑定"的边界，也会让构建机的 typelib
# 去驱动用户系统里版本不同的库。下面把这件事固化成断言：Linux spec 必须用
# gi_hidden_imports() 声明绑定、用 GI_REPOSITORY_EXCLUDES 挡住 gi.repository.*
# 节点、用 filter_system_libraries() 剔掉系统库；Windows spec 一条都不引入
# （Windows 走 edgechromium 后端，产物维持原样）。
# 这些库必须从产物里剔除：打进去会与系统 WebKitGTK 依赖的那份同时进进程。
SYSTEM_LIBS_MUST_GO = [
    'libgirepository-1.0.so.1',
    'libgirepository-2.0.so.0',
    'libglib-2.0.so.0',
    'libgobject-2.0.so.0',
    'libgio-2.0.so.0',
    'libgmodule-2.0.so.0',
    'libgthread-2.0.so.0',
    'libffi.so.8',
    'libgtk-3.so.0',
    'libgdk-3.so.0',
    'libwebkit2gtk-4.1.so.0',
    'libjavascriptcoregtk-4.1.so.0',
    'libsoup-3.0.so.0',
]
# 这些必须留在产物里：过滤规则只能命中系统 GUI 库，不能误伤解释器与加密库。
SYSTEM_LIBS_MUST_STAY = [
    '_gi.cpython-315-x86_64-linux-gnu.so',
    'libcairo.so.2',
    'libpython3.15.so.1.0',
    'libssl.so.3',
]
# gi.repository.* 里至少这些命名空间要被排除（pywebview GTK 后端导入的，
# 以及 gi.overrides.Gdk 老分支会碰到、会把 cairo typelib 与 libcairo 带进来的）
GI_EXCLUDES_REQUIRED = [
    'gi.repository.Gtk',
    'gi.repository.WebKit2',
    'gi.repository.Soup',
    'gi.repository.cairo',
]
GI_BINDING_MODULES = ['gi', 'gi.repository', 'gi.overrides']


def _contains_call(node: ast.AST, func_name: str) -> bool:
    """AST 子树里是否调用了 func_name()（不关心调用点写在哪一层表达式里）。"""
    return any(
        isinstance(inner, ast.Call) and getattr(inner.func, 'id', '') == func_name
        for inner in ast.walk(node)
    )


def check_linux_window_packaging(errors: list) -> None:
    """Linux 窗口绑定进包、系统 GTK/glib 库不进包，且 Windows spec 不受影响。"""
    try:
        spec_module = _spec_common()
    except Exception as e:  # pragma: no cover - 导入失败就是硬错误
        _fail(errors, f'无法导入 spec_common（Linux 窗口规则）: {e}')
        return

    for name in ('gi_hidden_imports', 'filter_system_libraries', 'filter_system_data',
                 'GI_REPOSITORY_EXCLUDES'):
        if not hasattr(spec_module, name):
            _fail(errors, f'spec_common 缺少 Linux 桌面窗口规则所需的 {name}')
    if errors:
        return

    # 过滤行为：系统库全剔，其它二进制原样保留
    toc = [
        (name, f'/usr/lib/x86_64-linux-gnu/{name}', 'BINARY')
        for name in SYSTEM_LIBS_MUST_GO + SYSTEM_LIBS_MUST_STAY
    ]
    kept = {str(entry[0]) for entry in spec_module.filter_system_libraries(toc)}
    for name in SYSTEM_LIBS_MUST_GO:
        if name in kept:
            _fail(errors, f'spec_common.filter_system_libraries 没有剔除系统库 {name}'
                          f'（它必须由系统提供，否则会与系统那份 glib 同时进进程）')
    for name in SYSTEM_LIBS_MUST_STAY:
        if name not in kept:
            _fail(errors, f'spec_common.filter_system_libraries 误删了 {name}（它必须随产物分发）')

    # typelib 数据：gi 钩子收集进来的 gi_typelibs/ 必须剔除，其他数据原样保留
    datas = [
        ('gi_typelibs/cairo-1.0.typelib', '/usr/lib/girepository-1.0/cairo-1.0.typelib', 'DATA'),
        ('shell/frontend/dist/index.html',
         '/src/shell/frontend/dist/index.html', 'DATA'),
    ]
    kept_data = [str(entry[0]) for entry in spec_module.filter_system_data(datas)]
    if any(name.startswith('gi_typelibs/') for name in kept_data):
        _fail(errors, 'spec_common.filter_system_data 没有剔除 gi_typelibs/ 下的 typelib'
                      '（构建机的 typelib 会去驱动用户系统里版本不同的库）')
    if 'shell/frontend/dist/index.html' not in kept_data:
        _fail(errors, 'spec_common.filter_system_data 误删了前端产物')

    # 绑定只在构建环境真的装了 PyGObject 时才声明
    binding_modules = spec_module.gi_hidden_imports()
    if importlib.util.find_spec('gi') is None:
        if binding_modules:
            _fail(errors, f'本机没有 PyGObject 时 gi_hidden_imports() 应为空，实际 {binding_modules}')
    else:
        for name in GI_BINDING_MODULES:
            if name not in binding_modules:
                _fail(errors, f'gi_hidden_imports() 缺少 {name}')

    excludes = list(spec_module.GI_REPOSITORY_EXCLUDES)
    for name in GI_EXCLUDES_REQUIRED:
        if name not in excludes:
            _fail(errors, f'GI_REPOSITORY_EXCLUDES 缺少 {name}：它的 gi 钩子会把 GTK/WebKitGTK '
                          f'的 typelib 与共享库链打进产物')

    # Linux spec 必须真的用上这三条规则（改了 spec 却没接入会静默失效）
    linux_path = SPEC_DIR / 'cubby-linux.spec'
    windows_path = SPEC_DIR / 'cubby.spec'
    if linux_path.is_file():
        linux_source = linux_path.read_text(encoding='utf-8')
        try:
            linux_tree = ast.parse(linux_source)
        except SyntaxError as e:
            _fail(errors, f'cubby-linux.spec 语法错误: {e}')
            linux_tree = None
        if linux_tree is not None:
            hiddenimports_ok = any(
                isinstance(node, ast.keyword) and node.arg == 'hiddenimports'
                and _contains_call(node.value, 'gi_hidden_imports')
                for node in ast.walk(linux_tree)
            )
            if not hiddenimports_ok:
                _fail(errors, 'cubby-linux.spec 的 hiddenimports 没有接入 gi_hidden_imports()'
                              '（Linux 产物会开不了窗口）')
            filter_ok = any(
                isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Attribute) and target.attr == 'binaries'
                    and isinstance(target.value, ast.Name) and target.value.id == 'a'
                    for target in node.targets
                )
                and _contains_call(node.value, 'filter_system_libraries')
                for node in ast.walk(linux_tree)
            )
            if not filter_ok:
                _fail(errors, 'cubby-linux.spec 没有用 filter_system_libraries() 过滤 a.binaries'
                              '（系统 glib/GTK 会被打进产物）')
            datas_ok = any(
                isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Attribute) and target.attr == 'datas'
                    and isinstance(target.value, ast.Name) and target.value.id == 'a'
                    for target in node.targets
                )
                and _contains_call(node.value, 'filter_system_data')
                for node in ast.walk(linux_tree)
            )
            if not datas_ok:
                _fail(errors, 'cubby-linux.spec 没有用 filter_system_data() 过滤 a.datas'
                              '（构建机的 typelib 会被打进产物）')
        if 'GI_REPOSITORY_EXCLUDES' not in linux_source:
            _fail(errors, 'cubby-linux.spec 没有用 GI_REPOSITORY_EXCLUDES 作为 excludes'
                          '（gi 钩子会把 GTK/WebKitGTK 的 typelib 与共享库链打进产物）')
    if windows_path.is_file():
        windows_source = windows_path.read_text(encoding='utf-8')
        for name in ('gi_hidden_imports', 'filter_system_libraries', 'filter_system_data',
                     'GI_REPOSITORY_EXCLUDES'):
            if name in windows_source:
                _fail(errors, f'cubby.spec（Windows）引入了 {name}：Windows 走 edgechromium，'
                              f'产物必须保持不引入 GTK 绑定')


# ── 发布包里的 web-only 启动器 ──────────────────────────────────────
# `Cubby-Web.cmd` / `cubby-web.sh` 是"只跑 HTTP 服务"的入口，内容只有一行 exec，
# 不在运行时被 Python import —— 构建链漏收它们不会有任何测试变红（只是用户找不到
# 无头入口）。所以这里把存在性、平台归属、行尾与"只透传参数"的边界固化成断言。
WEB_ONLY_DIR = SPEC_DIR / 'web-only'
WEB_ONLY_CMD = WEB_ONLY_DIR / 'Cubby-Web.cmd'
WEB_ONLY_SH = WEB_ONLY_DIR / 'cubby-web.sh'


def check_web_only_launchers(errors: list) -> None:
    """两个启动器存在、行尾正确、只 exec 主程序，且 spec_common 按平台给出正确那份。"""
    for path in (WEB_ONLY_CMD, WEB_ONLY_SH):
        if not path.is_file():
            _fail(errors, f'缺少 web-only 启动器: {path.relative_to(PROJECT_ROOT)}')
    if not (WEB_ONLY_CMD.is_file() and WEB_ONLY_SH.is_file()):
        return

    cmd_bytes = WEB_ONLY_CMD.read_bytes()
    sh_bytes = WEB_ONLY_SH.read_bytes()
    cmd_text = cmd_bytes.decode('utf-8')
    sh_text = sh_bytes.decode('utf-8')

    # 行尾：cmd.exe 只可靠处理 CRLF；sh 带 CR 会在 Linux 上报 "not found"
    if b'\r\n' not in cmd_bytes or cmd_bytes.replace(b'\r\n', b'').count(b'\n'):
        _fail(errors, 'Cubby-Web.cmd 不是纯 CRLF 行尾')
    if b'\r' in sh_bytes:
        _fail(errors, 'cubby-web.sh 含 CR（CRLF 的 shell 脚本在 Linux 上无法执行）')

    # 边界：只允许"找同目录的主程序 + 透传参数 + --web-only"，不复制探测/降级逻辑
    for needle in ('--web-only', '%~dp0'):
        if needle not in cmd_text:
            _fail(errors, f'Cubby-Web.cmd 缺少 {needle}（要用脚本所在目录找 Cubby.exe）')
    if not sh_text.startswith('#!/bin/sh\n'):
        _fail(errors, "cubby-web.sh 首行必须是 '#!/bin/sh'")
    for needle in ('exec', '--web-only', 'dirname'):
        if needle not in sh_text:
            _fail(errors, f'cubby-web.sh 缺少 {needle}')
    for text, name in ((cmd_text, 'Cubby-Web.cmd'), (sh_text, 'cubby-web.sh')):
        # 便携模式靠可执行文件旁的 portable.txt 判定，cwd 必须保持调用方语义
        if 'cd ' in text:
            _fail(errors, f'{name} 里出现 cd：会改变调用方的 cwd（便携模式靠 exe 旁的 portable.txt）')

    # spec_common.web_only_launchers() 必须按平台给出对应的那一份
    try:
        getter = _spec_common().web_only_launchers
    except Exception as e:  # pragma: no cover - 导入/属性缺失都是硬错误
        _fail(errors, f'spec_common 缺少 web_only_launchers(): {e}')
        return

    current = WEB_ONLY_CMD if sys.platform.startswith('win') else WEB_ONLY_SH
    for platform_name, expected in (('win32', WEB_ONLY_CMD), ('linux', WEB_ONLY_SH),
                                    (None, current)):
        try:
            entries = getter(platform_name) if platform_name is not None else getter()
        except Exception as e:
            _fail(errors, f'web_only_launchers({platform_name!r}) 调用失败: {e}')
            continue
        # 目标目录必须是 '.'：PyInstaller 6 用 `.` 表示产物根目录，空串会被
        # `Invalid (SRC, DEST_DIR) tuple` 直接拒绝（真实构建里踩过）。
        if len(entries) != 1 or str(entries[0][1]) != '.':
            _fail(errors, f'web_only_launchers({platform_name!r}) 应只返回一项且目标目录为 "."，'
                          f'实际 {entries}')
            continue
        source = Path(str(entries[0][0]))
        if not source.is_file() or source.resolve() != expected.resolve():
            _fail(errors, f'web_only_launchers({platform_name!r}) 应指向 '
                          f'{expected.relative_to(PROJECT_ROOT)}，实际 {entries[0][0]}')


def main() -> int:
    errors: list = []
    check_specs_exist(errors)
    check_specs_parse_and_share_rules(errors)
    check_collect_data_files(errors)
    check_hidden_imports(errors)
    check_linux_window_packaging(errors)
    check_web_only_launchers(errors)

    if errors:
        print('check_packaging: FAILED')
        for e in errors:
            print(f'  - {e}')
        return 1
    print(f'check_packaging: OK（{len(SPECS)} 份 spec + 收集规则 + HIDDEN_IMPORTS 覆盖 + '
          f'Linux 窗口绑定/系统库规则 + web-only 启动器）')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
