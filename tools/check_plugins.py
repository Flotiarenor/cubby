#!/usr/bin/env python3
"""Cubby 插件规范检查器。

检查项：
- manifest.json 可解析、name 与目录名一致、frontend/backend 声明完整
- 每个 manifest 字段都必须有读取方（RUNTIME_FIELD_READERS），
  或明确登记为运行时无效果（CHECKER_ONLY_FIELDS / DOC_ONLY_FIELDS）；登记表本身也会自检
- frontend/backend 入口文件存在且不越界
- route 合法、保留路由、跨插件不重复
- dependencies 是字符串数组、引用存在且不依赖自身
- minShellVersion 不超过当前 shell 版本
- 插件目录内不得残留 settings.json 或旧版 _save_settings_to_file 代码
- 前端 UI 契约（docs/plugin-ui-guide.md）：
  引用了未定义的 CSS 变量、使用原生 alert/confirm 是 error；
  !important、与壳逐值相同的关键帧、越权使用 `obx-` 前缀的关键帧是 warning
- 后端类可导入、继承 PluginBase、settings_schema 结构合法
- 会用到设置弹窗的插件必须把 get_settings / save_settings 登记进 register_api()
  （漏登记表现为"弹窗打得开、字段全是默认值、保存必然失败"，静默无报错）
- 已规划但未实装的 kind / runtime 只告警不阻断

用法：
    python tools/check_plugins.py
    python tools/check_plugins.py --no-load
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
DEFAULT_PLUGINS_DIR = PROJECT_ROOT / 'plugins'
RESERVED_ROUTES = {'/', '/settings'}
# 目录列表类型是 directory：base.js 的 type:"directory" 分支调用共享组件
# window.FolderPicker.createList（实现在 shell/frontend/public/shell/folder-picker.js）；
# folder 是文档里曾出现过但从未实装的旧名，保留在允许列表里避免老插件被误判为错误；
# info 是只读信息行（base.js 渲染成 .field-info，值由 get_settings() 给、不参与保存，
# PluginBase.save_settings 也把它排除在可写键外）
ALLOWED_SCHEMA_TYPES = {'text', 'number', 'range', 'select', 'checkbox', 'switch', 'textarea',
                        'directory', 'folder', 'info'}

# ===== 设置 API 登记（"设置弹窗静默失效"的守卫）=====
# 壳的设置弹窗（插件自己的 openSettingsModal、内嵌页请宿主渲染的
# HostChannel.requestSettings）最终都走两条 `Bridge.call`：`get_settings` 取当前值、
# `save_settings` 落盘，即 `POST /api/<插件>__<方法>`；而 `PluginManager` 只会为每个
# 插件额外登记 `<插件>__get_settings_schema`（plugin_manager.py:566-572），其余全看
# `register_api()`。漏登记的表现是**静默**的：弹窗打得开、每个字段显示 schema 默认值、
# 点保存必然"保存失败"，前端没有堆栈、读代码也看不出来（image-cleaner 与 group-mesh
# 都这样漏过，见 docs/plugin-guide.md §7.2）。
SETTINGS_API_KEYS = ('get_settings', 'save_settings')
# 后端登记形态：`'get_settings': self.get_settings`（image-viewer 把 save 映射到
# `save_folder`，键名仍是 save_settings，所以按**键名**判定而不是方法名）
SETTINGS_API_KEY_DECL_RE = re.compile(r"""['"](get_settings|save_settings)['"]\s*:""")
# 前端"会打开设置弹窗"的三种写法
FRONTEND_SETTINGS_MODAL_RES = (
    re.compile(r'openSettingsModal\s*\('),
    re.compile(r'requestSettings\s*\('),
    re.compile(r"""Bridge\.call\(\s*['"](?:get_settings|save_settings)['"]"""),
)
# 设置项上的可选标记（除 type/default/min/max/options/help 之外）：
#   "secret": True —— 申请 Shell 文件防护：该插件设置文件不得被文件路由返回，
#   见 PluginBase.get_protected_paths() 与 docs/plugin-guide.md §7.2
#   "admin_only": True —— 该设置项的改动需要管理员主体：它会改变插件对外的能力
#   边界（媒体根、朗读端点一类），见 PluginBase.save_settings() 与
#   docs/plugin-guide.md §7.2
#
# 键名里"看起来是凭据"的词：命中却没声明 secret 就是一条真实泄露路径。
# 匹配方式：先把键名规范化成「小写 + 去掉非字母数字」（refreshToken / API_TOKEN /
# api-token → refreshtoken / apitoken / apitoken），再看是否含下列词。
# 早期用 `(?:^|_)(?:token|…)(?:$|_)` 的正则（区分大小写、只认下划线边界）：
# 实测 `API_TOKEN` / `Api_Token` / `refreshToken` / `privateKey` / `PASSWORD`
# 全部漏过 —— 而"凭据类键名但门禁没拦住"正是这条规则唯一要防的事。
# 不含裸 "key"：那会把 keyboard_shortcut 之类误判。
SECRET_KEY_WORDS = (
    'token', 'secret', 'password', 'passwd', 'pwd', 'credential', 'credentials',
    'apikey', 'cookie', 'session', 'privatekey', 'accesskey',
)
PLUGIN_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9-_]*$')
LEGACY_SETTINGS_MARKERS = ('settings_file', '_save_settings_to_file')
LOCAL_SIBLING_LOADER_MARKER = 'def _load_sibling'


def looks_like_secret_key(key) -> bool:
    """键名是否像凭据（大小写与分隔符无关）。"""
    normalized = re.sub(r'[^a-z0-9]', '', str(key).lower())
    return any(word in normalized for word in SECRET_KEY_WORDS)

# ===== manifest 字段读取方登记表 =====
# 开发指南一度教了 4 个"代码根本不读"的字段：照文档写的第三方作者会遇到
# "我按文档填了却没效果"，而作者只会默默放弃 —— 这类问题必须由机器发现。
#
# 每条形如 字段路径 -> [(读取方文件, 源码里定位它的片段)]。
# 检查器会核对片段确实存在：一旦有人删改读取方，登记表过期会立刻报错，
# 而不是悄悄退化成一张没人维护的表格。
RUNTIME_FIELD_READERS: Dict[str, List[Tuple[str, str]]] = {
    'name': [('shell/backend/plugin_manager.py', "data.get('name')")],
    'displayName': [('shell/backend/plugin_manager.py', "'displayName', m['name']")],
    'icon': [('shell/backend/plugin_manager.py', "'icon', 'icon:package'")],
    'hidden': [('shell/backend/plugin_manager.py', "m.get('hidden')")],
    'keepAlive': [('shell/backend/plugin_manager.py', "'keepAlive'")],
    'dependencies': [('shell/backend/plugin_manager.py', "'dependencies'")],
    'libs': [('shell/backend/plugin_manager.py', "manifest.get('libs'")],
    'backend.entry': [('shell/backend/plugin_manager.py', "backend_cfg.get('entry'")],
    'backend.class': [('shell/backend/plugin_manager.py', "backend_cfg.get('class'")],
    'frontend.route': [('shell/backend/plugin_manager.py', "frontend['route']")],
    'frontend.chrome': [('shell/backend/plugin_manager.py', "frontend.get('chrome')")],
}

# 白名单只收有运行期读取方的字段：`content`（内容归属枚举）与
# `status.kind: "text"` 曾经可声明但从未被壳读取，已从白名单与插件 manifest 删除 ——
# `nav[].dynamic` 由 `tools/plugin_ui_audit.py` 与动态频道组消费，在此保留并校验为布尔值。
_ALLOWED_CHROME_KEYS = frozenset({
    'brand', 'rail', 'nav', 'sidebarOrder', 'toolbar', 'search', 'status', 'freshness', 'extensions',
})
_ALLOWED_CHROME_BRAND_KEYS = frozenset({'icon', 'title', 'subtitle', 'accent'})
_ALLOWED_CHROME_NAV_KEYS = frozenset({
    'id', 'section', 'visible', 'collapsible', 'collapsed', 'dynamic', 'items', 'headerAction',
})
_ALLOWED_CHROME_NAV_ACTION_KEYS = frozenset({'id', 'title', 'icon'})
_ALLOWED_CHROME_ITEM_KEYS = frozenset({'id', 'label', 'icon', 'badge', 'badgeVariant', 'meta', 'visible'})
_ALLOWED_CHROME_ACTION_KEYS = frozenset({
    'id', 'label', 'icon', 'variant', 'kind', 'placement', 'visible', 'disabled', 'active', 'iconOnly',
})
_ALLOWED_CHROME_SEARCH_KEYS = frozenset({'placeholder', 'enabled'})
_ALLOWED_CHROME_STATUS_KEYS = frozenset({'kind', 'items'})
_ALLOWED_CHROME_EXTENSION_KEYS = frozenset({'placement', 'title'})
_CHROME_ACTION_VARIANTS = frozenset({'default', 'primary', 'danger'})
_CHROME_ACTION_KINDS = frozenset({'button', 'text', 'badge'})
_CHROME_ACTION_PLACEMENTS = frozenset({'leading', 'trailing'})
_CHROME_STATUS_KINDS = frozenset({'dot-text', 'eq-text'})


def _check_chrome_schema(frontend: dict, where: str) -> List[str]:
    """校验 `frontend.chrome`：壳渲染页面骨架时读的就是这份声明。

    声明写错不会报错，只会渲染出空侧栏/没有动作的顶栏，因此在这里把形状固定下来。
    """
    chrome = frontend.get('chrome')
    if chrome is None:
        return []
    if not isinstance(chrome, dict):
        return [f'{where} frontend.chrome 必须是对象']
    errors: List[str] = []
    unknown = set(chrome) - _ALLOWED_CHROME_KEYS
    if unknown:
        errors.append(f'{where} frontend.chrome 含未知字段 {sorted(unknown)}')

    if 'rail' in chrome and not isinstance(chrome['rail'], bool):
        errors.append(f'{where} frontend.chrome.rail 必须是 true/false')

    brand = chrome.get('brand')
    if not isinstance(brand, dict):
        errors.append(f'{where} frontend.chrome.brand 必须是对象')
    else:
        unknown = set(brand) - _ALLOWED_CHROME_BRAND_KEYS
        if unknown:
            errors.append(f'{where} frontend.chrome.brand 含未知字段 {sorted(unknown)}')
        for key in ('title', 'subtitle', 'accent'):
            if key in brand and not isinstance(brand[key], str):
                errors.append(f'{where} frontend.chrome.brand.{key} 必须是字符串')
        if 'icon' in brand and (not isinstance(brand['icon'], str)
                                or not brand['icon'].startswith('icon:')):
            errors.append(f'{where} frontend.chrome.brand.icon 必须是 icon:<名字>')

    nav = chrome.get('nav')
    if not isinstance(nav, list) or not nav:
        errors.append(f'{where} frontend.chrome.nav 必须是非空数组')
    else:
        seen: set[str] = set()
        for gi, group in enumerate(nav):
            if not isinstance(group, dict):
                errors.append(f'{where} frontend.chrome.nav[{gi}] 必须是对象')
                continue
            unknown = set(group) - _ALLOWED_CHROME_NAV_KEYS
            if unknown:
                errors.append(f'{where} frontend.chrome.nav[{gi}] 含未知字段 {sorted(unknown)}')
            if 'section' in group and not isinstance(group['section'], str):
                errors.append(f'{where} frontend.chrome.nav[{gi}].section 必须是字符串')
            if 'id' in group and (not isinstance(group['id'], str) or not group['id'].strip()):
                errors.append(f'{where} frontend.chrome.nav[{gi}].id 必须是非空字符串')
            for bool_key in ('visible', 'collapsible', 'collapsed', 'dynamic'):
                if bool_key in group and not isinstance(group[bool_key], bool):
                    errors.append(f'{where} frontend.chrome.nav[{gi}].{bool_key} 必须是 true/false')
            if 'headerAction' in group:
                action = group['headerAction']
                at = f'{where} frontend.chrome.nav[{gi}].headerAction'
                if not isinstance(action, dict):
                    errors.append(f'{at} 必须是对象')
                else:
                    unknown = set(action) - _ALLOWED_CHROME_NAV_ACTION_KEYS
                    if unknown:
                        errors.append(f'{at} 含未知字段 {sorted(unknown)}')
                    action_id = action.get('id')
                    if not isinstance(action_id, str) or not re.fullmatch(r'[a-z0-9-]{1,32}', action_id):
                        errors.append(f'{at}.id 必须匹配 [a-z0-9-]{{1,32}}')
                    title = action.get('title')
                    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 64:
                        errors.append(f'{at}.title 必须是 1~64 个字符的非空字符串')
                    icon = action.get('icon')
                    if icon is not None and (
                        not isinstance(icon, str)
                        or not re.fullmatch(r'icon:[a-z0-9-]+', icon)
                    ):
                        errors.append(f'{at}.icon 必须是 icon:<名字>')
            items = group.get('items')
            if not isinstance(items, list) or not items:
                errors.append(f'{where} frontend.chrome.nav[{gi}].items 必须是非空数组')
                continue
            for ii, item in enumerate(items):
                at = f'{where} frontend.chrome.nav[{gi}].items[{ii}]'
                if not isinstance(item, dict):
                    errors.append(f'{at} 必须是对象')
                    continue
                unknown = set(item) - _ALLOWED_CHROME_ITEM_KEYS
                if unknown:
                    errors.append(f'{at} 含未知字段 {sorted(unknown)}')
                for key in ('id', 'label'):
                    if not isinstance(item.get(key), str) or not item[key].strip():
                        errors.append(f'{at}.{key} 必须是非空字符串')
                if isinstance(item.get('id'), str):
                    if item['id'] in seen:
                        errors.append(f'{at}.id={item["id"]!r} 重复')
                    seen.add(item['id'])
                if 'icon' in item and (not isinstance(item['icon'], str)
                                       or not item['icon'].startswith('icon:')):
                    errors.append(f'{at}.icon 必须是 icon:<名字>')
                if 'badge' in item and not isinstance(item['badge'], str):
                    errors.append(f'{at}.badge 必须是字符串')
                if 'badgeVariant' in item and (
                        not isinstance(item['badgeVariant'], str)
                        or item['badgeVariant'] not in ('default', 'danger', 'muted')):
                    errors.append(f"{at}.badgeVariant 必须是 ['danger', 'default', 'muted'] 之一")
                if 'meta' in item and not isinstance(item['meta'], str):
                    errors.append(f'{at}.meta 必须是字符串')
                if 'visible' in item and not isinstance(item['visible'], bool):
                    errors.append(f'{at}.visible 必须是 true/false')

    toolbar = chrome.get('toolbar', [])
    if not isinstance(toolbar, list):
        errors.append(f'{where} frontend.chrome.toolbar 必须是数组')
    else:
        seen = set()
        for ai, action in enumerate(toolbar):
            at = f'{where} frontend.chrome.toolbar[{ai}]'
            if not isinstance(action, dict):
                errors.append(f'{at} 必须是对象')
                continue
            unknown = set(action) - _ALLOWED_CHROME_ACTION_KEYS
            if unknown:
                errors.append(f'{at} 含未知字段 {sorted(unknown)}')
            for key in ('id', 'label'):
                if not isinstance(action.get(key), str) or not action[key].strip():
                    errors.append(f'{at}.{key} 必须是非空字符串')
            if isinstance(action.get('id'), str):
                if action['id'] in seen:
                    errors.append(f'{at}.id={action["id"]!r} 重复')
                seen.add(action['id'])
            if 'icon' in action and (not isinstance(action['icon'], str)
                                     or not action['icon'].startswith('icon:')):
                errors.append(f'{at}.icon 必须是 icon:<名字>')
            if 'variant' in action and (
                    not isinstance(action['variant'], str)
                    or action['variant'] not in _CHROME_ACTION_VARIANTS):
                errors.append(f'{at}.variant 必须是 {sorted(_CHROME_ACTION_VARIANTS)} 之一')
            if 'kind' in action and (
                    not isinstance(action['kind'], str)
                    or action['kind'] not in _CHROME_ACTION_KINDS):
                errors.append(f'{at}.kind 必须是 {sorted(_CHROME_ACTION_KINDS)} 之一')
            if 'placement' in action and (
                    not isinstance(action['placement'], str)
                    or action['placement'] not in _CHROME_ACTION_PLACEMENTS):
                errors.append(
                    f'{at}.placement 必须是 {sorted(_CHROME_ACTION_PLACEMENTS)} 之一')
            for key in ('visible', 'disabled', 'active', 'iconOnly'):
                if key in action and not isinstance(action[key], bool):
                    errors.append(f'{at}.{key} 必须是 true/false')

    status = chrome.get('status')
    if status is not None and not isinstance(status, bool):
        if not isinstance(status, dict):
            errors.append(f'{where} frontend.chrome.status 必须是 true/false 或对象')
        else:
            unknown = set(status) - _ALLOWED_CHROME_STATUS_KEYS
            if unknown:
                errors.append(f'{where} frontend.chrome.status 含未知字段 {sorted(unknown)}')
            if 'kind' in status and (
                    not isinstance(status['kind'], str)
                    or status['kind'] not in _CHROME_STATUS_KINDS):
                errors.append(f'{where} frontend.chrome.status.kind 必须是 '
                              f'{sorted(_CHROME_STATUS_KINDS)} 之一')
            items = status.get('items')
            if items is not None:
                if not isinstance(items, list):
                    errors.append(f'{where} frontend.chrome.status.items 必须是数组')
                else:
                    for si, item in enumerate(items):
                        if not isinstance(item, dict):
                            errors.append(f'{where} frontend.chrome.status.items[{si}] 必须是对象')
                            continue
                        for key in ('id', 'text'):
                            if not isinstance(item.get(key), str) or not item[key].strip():
                                errors.append(f'{where} frontend.chrome.status.items[{si}].{key} '
                                              f'必须是非空字符串')

    search = chrome.get('search')
    if search is not None:
        if not isinstance(search, dict):
            errors.append(f'{where} frontend.chrome.search 必须是对象')
        else:
            unknown = set(search) - _ALLOWED_CHROME_SEARCH_KEYS
            if unknown:
                errors.append(f'{where} frontend.chrome.search 含未知字段 {sorted(unknown)}')
            if 'placeholder' in search and not isinstance(search['placeholder'], str):
                errors.append(f'{where} frontend.chrome.search.placeholder 必须是字符串')
            if 'enabled' in search and not isinstance(search['enabled'], bool):
                errors.append(f'{where} frontend.chrome.search.enabled 必须是 true/false')

    extensions = chrome.get('extensions')
    if extensions is not None:
        if not isinstance(extensions, dict):
            errors.append(f'{where} frontend.chrome.extensions 必须是对象')
        else:
            unknown = set(extensions) - _ALLOWED_CHROME_EXTENSION_KEYS
            if unknown:
                errors.append(f'{where} frontend.chrome.extensions 含未知字段 {sorted(unknown)}')
            if 'placement' in extensions and extensions['placement'] != 'sidebar':
                errors.append(f'{where} frontend.chrome.extensions.placement 目前只支持 sidebar')
            if 'title' in extensions and not isinstance(extensions['title'], str):
                errors.append(f'{where} frontend.chrome.extensions.title 必须是字符串')

    sidebar_order = chrome.get('sidebarOrder')
    if sidebar_order is not None:
        if not isinstance(sidebar_order, list):
            errors.append(f'{where} frontend.chrome.sidebarOrder 必须是数组')
        elif not all(isinstance(key, str) and key for key in sidebar_order):
            errors.append(f'{where} frontend.chrome.sidebarOrder 只能包含非空字符串')

    fresh = chrome.get('freshness')
    if fresh is not None and not isinstance(fresh, (bool, dict)):
        errors.append(f'{where} frontend.chrome.freshness 必须是 true/false 或对象')
    if isinstance(fresh, dict) and 'unit' in fresh and not isinstance(fresh['unit'], str):
        errors.append(f'{where} frontend.chrome.freshness.unit 必须是字符串')
    return errors


# 只被检查器消费的字段：运行时没有任何读取方。
# 必须与 RUNTIME_FIELD_READERS 分开登记 —— 否则把"检查器读自己"填进读取方表，
# 就等于让"每个字段都必须有读取方"这条规则空转满足（minShellVersion 曾长期如此：
# 全仓库只有检查器提到它，旧版 shell 加载声明了高版本要求的插件时既不告警也不进 /status）。
CHECKER_ONLY_FIELDS: Dict[str, str] = {
    'frontend.entry': '壳固定加载 frontend/index.html，此字段只用于校验入口与引用资源存在',
    'version': '只校验 x.y.z 格式，不参与任何运行时逻辑',
    'minShellVersion': '检查器会拒绝高于当前 shell 的声明，但运行时既不告警也不拒绝加载',
    'kind': '仅登记规划中的 kind="local-adapter"，实装前不产生任何运行时效果',
}

# 有意不参与运行时逻辑的字段：允许存在，但指南必须写明"不读"。
DOC_ONLY_FIELDS: Dict[str, str] = {
    'description': '仅供文档/说明，运行时与壳都不读（界面用 displayName + icon）',
    'author': '仅作文档标注，代码不读',
    'permissions': '仅作知情明示，不做运行时强制，也不在设置页展示',
    'runtime': '规划中的字段，尚未实装，运行时没有任何读取方（照它写插件不会生效）',
}


def get_shell_version() -> str:
    try:
        package_json = PROJECT_ROOT / 'shell' / 'frontend' / 'package.json'
        return json.loads(package_json.read_text(encoding='utf-8')).get('version', '0.0.0')
    except Exception:
        return '0.0.0'


def parse_version(value: str) -> Tuple[int, ...]:
    parts = re.findall(r'\d+', value or '')[:3]
    return tuple(int(part) for part in parts) or (0, 0, 0)


def _read_manifest(plugin_dir: Path) -> Tuple[Path, dict | None, str | None]:
    manifest_path = plugin_dir / 'manifest.json'
    try:
        data = json.loads(manifest_path.read_text(encoding='utf-8'))
    except Exception as exc:
        return manifest_path, None, f'manifest.json 无法读取或不是合法 UTF-8 JSON: {exc}'
    if not isinstance(data, dict):
        return manifest_path, None, 'manifest 必须是 JSON 对象'
    return manifest_path, data, None


def _entry_is_safe(plugin_dir: Path, entry: str) -> bool:
    try:
        full = (plugin_dir / entry).resolve()
        return full.is_relative_to(plugin_dir.resolve()) and full.is_file()
    except Exception:
        return False


def _check_frontend_assets(plugin_dir: Path, frontend_entry: str) -> List[str]:
    """校验 index.html 引用的本地 script/css 资源都存在且不越界。"""
    errors: List[str] = []
    index_path = plugin_dir / frontend_entry
    try:
        html = index_path.read_text(encoding='utf-8')
    except Exception as exc:
        return [f'frontend.entry 无法读取: {exc}']
    base_dir = index_path.parent
    for match in re.findall(r'(?:src|href)="([^"]+)"', html):
        if match.startswith(('/', 'http://', 'https://', '//', 'data:', '#')):
            continue
        try:
            asset = (base_dir / match.split('?', 1)[0].split('#', 1)[0]).resolve()
            if not asset.is_relative_to(plugin_dir.resolve()) or not asset.is_file():
                errors.append(f'frontend 资源缺失或越界: {match}')
        except Exception:
            errors.append(f'frontend 资源路径无效: {match}')
    return errors



# ===== 前端 UI 契约（docs/plugin-ui-guide.md）=====
# 动机来自一次全仓取证：壳早已注入统一层（variables.css / shared.css / base.css /
# effects.css / base.js），
# 但插件各自抄了一份，而抄错有三种形态，都"不报错、只是静默失效"，读代码看不出来：
#   1. var(--color-text, #666)     —— 壳里根本没有这个名字，永远退回字面量（整页不换肤）
#   2. var(--text-danger, #e5484d) —— 猜了个相近名字（错误色不跟随主题）
#   3. var(--mp-glass, …)          —— 引用了别的插件的私有 token（恒取兜底）
# 原生 alert/confirm 另算一类：它们会打断宿主面板里的操作流，且不可被主题化。
SHELL_STYLE_FILES = (
    'shell/frontend/public/shell/variables.css',
    'shell/frontend/public/shell/shared.css',
    'shell/frontend/public/shell/base.css',
    'shell/frontend/public/shell/effects.css',
    'shell/frontend/public/shell/folder-picker.css',
    'shell/frontend/public/shell/freshness.css',
    'shell/frontend/src/styles/shell.css',
)
# 壳脚本写入、插件只读的变量：它们不在任何 CSS 里声明，靠 JS setProperty 赋值。
# 与 manifest 的读取方登记表同理 —— 每一条都要写清"谁写的"，否则等于把这条规则关掉。
FRAMEWORK_SET_VARS: Dict[str, str] = {
    '--obx-i': 'Motion.stagger() 给子元素写的交错序号（effects.css 只做 calc 取值）',
}
UI_TOKEN_DECL_RE = re.compile(r'(--[A-Za-z0-9-]+)\s*:')
UI_TOKEN_USE_RE = re.compile(r'var\(\s*(--[A-Za-z0-9-]+)')
UI_TOKEN_SET_RE = re.compile(r"""setProperty\(\s*['"](--[A-Za-z0-9-]+)['"]""")
UI_NATIVE_DIALOG_RE = re.compile(r'(?<![A-Za-z0-9_.$])(alert|confirm)\s*\(')
UI_IMPORTANT_RE = re.compile(r'!important')
# 关键帧正文里还有一层 `{}`（每个百分比/from-to 都是规则块），所以不能用 [^{}]*
UI_KEYFRAME_RE = re.compile(r'@keyframes\s+([A-Za-z0-9_-]+)\s*\{((?:[^{}]|\{[^{}]*\})*)\}')
UI_BLOCK_COMMENT_RE = re.compile(r'/\*.*?\*/', re.DOTALL)
UI_HTML_COMMENT_RE = re.compile(r'<!--.*?-->', re.DOTALL)
# 图标统一走壳的 sprite（`res/icons/` + `.obx-icon`，见 docs/plugin-ui-guide.md §5）。
# 拦截两类写法，它们都是"字形由系统字体决定"的来源：
#   1. 图形化 emoji（带颜色的表情/图形符号）；
#   2. 单独承担图标职能的符号字形（星、心、叉、齿轮、播放、暂停等，完整码位见下方正则）
#      ——不带颜色，但同样随系统字体变字重与基线。
# 刻意不拦（它们是文本标点，不是图标）：
#   * 句内作分隔符的箭头（→ ← ↔）与乘号（×）；
#   * 中文标点与排版符号（· — … 「」）。
#
# 区段逐个手写，不能图省事写成 `[\U0001F000-\U0001FAFF\u2700-\u27BF]`：
# 后两个区段含 dingbats 与杂项符号，其中箭头与 × 属于上面的"刻意不拦"。
UI_EMOJI_RE = re.compile(
    '['
    '\U0001F000-\U0001F0FF'   # 麻将/扑克
    '\U0001F100-\U0001F1FF'   # 带圈字母数字补充
    '\U0001F200-\U0001F2FF'   # 带圈表意文字补充
    '\U0001F300-\U0001F5FF'   # 杂项符号与图形
    '\U0001F600-\U0001F64F'   # 表情
    '\U0001F680-\U0001F6FF'   # 交通与地图符号
    '\U0001F700-\U0001F77F'   # 炼金术符号
    '\U0001F900-\U0001F9FF'   # 补充符号与图形
    '\U0001FA00-\U0001FAFF'   # 扩展 A
    ']'
)
# 符号字形：逐个列举而不是按区段，避免把 × 与箭头一起拦下（见上）。
# 注释里按码位标注用途，不写字形本身 —— 本文件被 emoji 门禁的理念约束，避免自己成为字形残留点。
UI_SYMBOL_GLYPH_RE = re.compile(
    '['
    '\u2605\u2606'            # U+2605/U+2606 实心/空心星（收藏）
    '\u2661\u2764'            # U+2661/U+2764 心形（喜欢）
    '\u2715\u2713\u2714'      # U+2715/U+2713/U+2714 叉与勾
    '\u2699\u26A0\u26D4'      # U+2699/U+26A0/U+26D4 齿轮、警告、禁止
    '\u2705\u274C'            # U+2705/U+274C 对勾与叉（彩色 emoji 呈现）
    '\u23F3\u23F8\u23F9'      # U+23F3/U+23F8/U+23F9 沙漏、暂停、停止
    '\u23EE\u23ED\u23EA\u23E9'  # U+23EE/U+23ED/U+23EA/U+23E9 上一曲/下一曲/快退/快进
    '\u2922\u2728\u2B50'      # U+2922/U+2728/U+2B50 展开、闪光、星
    '\u2B06\u2B07'            # U+2B06/U+2B07 上下箭头（emoji 呈现）
    '\u270E\u21BB\u26A1'      # U+270E/U+21BB/U+26A1 铅笔、环形箭头、闪电
    '\u25BC\u25B2\u25C0\u25B6'  # U+25BC/U+25B2/U+25C0/U+25B6 三角方向标记
    '\uFF0B\u2795'            # U+FF0B/U+2795 全角加号与粗加号
    '\u276E\u276F'            # U+276E/U+276F 书名号形状的方向标记
    ']'
)
# 前端与后端共用同一份策略：两处都要拦，否则"界面文案写在 Python 里"就成了后门。
UI_GLYPH_RES = (UI_EMOJI_RE, UI_SYMBOL_GLYPH_RE)
# 后端扩展/位置声明的图标值：必须是壳图标集的 `icon:<名字>`。
ICON_DECL_RE = re.compile(r"""["']icon["']\s*:\s*["']([^"']*)["']""")


def _normalize_css_body(body: str) -> str:
    return re.sub(r'\s+', ' ', body).strip()


def _shell_css_facts() -> Tuple[set, Dict[str, str]]:
    """壳样式里声明的变量集合，以及关键帧正文 → 名称（用于识别逐值抄写）。"""
    declared: set = set()
    keyframes: Dict[str, str] = {}
    for rel in SHELL_STYLE_FILES:
        path = PROJECT_ROOT / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except Exception:
            continue
        declared.update(UI_TOKEN_DECL_RE.findall(text))
        for name, body in UI_KEYFRAME_RE.findall(text):
            keyframes.setdefault(_normalize_css_body(body), name)
    return declared, keyframes


def _strip_js_comments(text: str) -> str:
    """去掉 JS 的块注释与行注释。

    行注释按"行内出现 // 就截断"处理：字符串里的 https:// 也会被截断，代价是**可能漏报**
    同一行后半段的 alert —— 这条规则宁可漏报，也不要因为一句注释里的示例代码误报。
    """
    return '\n'.join(line.split('//', 1)[0] for line in UI_BLOCK_COMMENT_RE.sub(' ', text).split('\n'))


def _frontend_files(plugin_dir: Path) -> Tuple[List[Path], List[Path], List[Path]]:
    root = plugin_dir / 'frontend'
    if not root.is_dir():
        return [], [], []
    css: List[Path] = []
    html: List[Path] = []
    js: List[Path] = []
    for path in sorted(root.rglob('*')):
        if not path.is_file() or '__pycache__' in path.parts:
            continue
        suffix = path.suffix.lower()
        if suffix == '.css':
            css.append(path)
        elif suffix == '.html':
            html.append(path)
        elif suffix == '.js':
            js.append(path)
    return css, html, js


def _check_frontend_ui(plugin_dir: Path) -> Tuple[List[str], List[str]]:
    """插件前端的 UI 契约检查（返回 errors, warnings，消息不带 [插件名] 前缀）。"""
    errors: List[str] = []
    warnings: List[str] = []
    css_files, html_files, js_files = _frontend_files(plugin_dir)
    if not (css_files or html_files or js_files):
        return errors, warnings

    texts: Dict[Path, str] = {}
    for path in css_files + html_files + js_files:
        try:
            texts[path] = path.read_text(encoding='utf-8')
        except Exception:
            continue

    shell_vars, shell_keyframes = _shell_css_facts()
    # 插件自己声明或运行时写入的变量都算"有来源"：声明可能在本文件、兄弟文件或 JS 里
    own_vars: set = set()
    for text in texts.values():
        own_vars.update(UI_TOKEN_DECL_RE.findall(text))
        own_vars.update(UI_TOKEN_SET_RE.findall(text))
    known_vars = shell_vars | own_vars | set(FRAMEWORK_SET_VARS)

    for path, text in texts.items():
        rel = path.relative_to(plugin_dir).as_posix()
        suffix = path.suffix.lower()

        # 未定义变量：同一文件里同一个名字只报一条，带上首次出现的行号与总处数
        unknown: Dict[str, List[int]] = {}
        for match in UI_TOKEN_USE_RE.finditer(text):
            name = match.group(1)
            if name in known_vars:
                continue
            unknown.setdefault(name, []).append(text.count('\n', 0, match.start()) + 1)
        for name, lines in unknown.items():
            extra = f'（本文件共 {len(lines)} 处，首个在 {rel}:{lines[0]}）' if len(lines) > 1 else f'（{rel}:{lines[0]}）'
            errors.append(
                f'引用了未定义的 CSS 变量 {name} {extra}：壳的 token 见 variables.css / effects.css；'
                f'插件私有变量请用 --<plugin>- 前缀并就地声明，JS 运行时写入的需有 setProperty 赋值'
            )

        # 原生 alert/confirm
        if suffix in ('.js', '.html'):
            scan = _strip_js_comments(text) if suffix == '.js' else UI_HTML_COMMENT_RE.sub(' ', text)
            for match in UI_NATIVE_DIALOG_RE.finditer(scan):
                line = scan.count('\n', 0, match.start()) + 1
                errors.append(
                    f'{rel}:{line} 用了原生 {match.group(1)}()：改用壳的 Toast.* / confirmDialog()'
                    f'（docs/plugin-ui-guide.md §5）'
                )

        # 图形化 emoji 与符号字形一律改为壳图标集里的图标（与未定义变量同为"静默不一致"类缺陷）。
        # 两轮存量已在图标迁移中清空（插件前端 137 处图形化 emoji、19 处符号字形），
        # 因此这条规则保持启用。
        if suffix in ('.css', '.html', '.js'):
            scan = text
            if suffix == '.js':
                scan = _strip_js_comments(text)
            elif suffix == '.html':
                scan = UI_HTML_COMMENT_RE.sub(' ', text)
            else:
                scan = UI_BLOCK_COMMENT_RE.sub(' ', text)
            seen_glyph: Dict[str, int] = {}
            for glyph_re in UI_GLYPH_RES:
                for match in glyph_re.finditer(scan):
                    char = match.group(0)
                    if char not in seen_glyph:
                        seen_glyph[char] = scan.count('\n', 0, match.start()) + 1
            for char, line in sorted(seen_glyph.items(), key=lambda item: item[1]):
                errors.append(
                    f'{rel}:{line} 出现图形化 emoji 或符号字形 {char}（U+{ord(char):04X}）：'
                    f'图标改用壳的图标集，'
                    f'写法 `<svg class="obx-icon"><use href="#名字"></use></svg>`（引用必须是同文档的 '
                    f'`#名字`，写外部文件路径在 WebView2 里不渲染）；拼字符串的场景用 '
                    f'`Icons.html(\'icon:名字\', 附加类名)`；'
                    f'图标名表与新增方式见 res/icons/icon_data.json / tools/fetch_lucide_icons.py'
                    f'（docs/plugin-ui-guide.md §5）'
                )

        # 以下两类只告警：它们是"可以有意为之"的写法，但必须先看见
        if suffix in ('.css', '.html'):
            for match in UI_IMPORTANT_RE.finditer(text):
                line = text.count('\n', 0, match.start()) + 1
                warnings.append(
                    f'{rel}:{line} 出现 !important：优先提高特异性（如 .xx-sidebar.view-sub-sidebar），'
                    f'确有必要时保留并写明理由'
                )
            for name, body in UI_KEYFRAME_RE.findall(text):
                if name.startswith('obx'):
                    warnings.append(
                        f'{rel} 声明了 @keyframes {name}：`obx-` 前缀属壳（effects.css），'
                        f'插件自有动画请改用 <plugin>- 前缀'
                    )
                    continue
                twin = shell_keyframes.get(_normalize_css_body(body))
                if twin:
                    warnings.append(
                        f'{rel} 的 @keyframes {name} 与壳的 {twin} 逐值相同：直接用关键帧名 {twin}，不必抄一份'
                    )
    return errors, warnings


def _check_schema(cls) -> List[str]:
    """校验后端类的 settings_schema，返回错误文本列表。"""
    errors: List[str] = []
    schema = getattr(cls, 'settings_schema', None)
    if schema is None:
        return errors
    if not isinstance(schema, list):
        return ['settings_schema 必须是 list']
    keys: set = set()
    for index, field in enumerate(schema):
        where = f'settings_schema[{index}]'
        if not isinstance(field, dict):
            errors.append(f'{where} 必须是对象')
            continue
        key = field.get('key')
        if not isinstance(key, str) or not key.strip():
            errors.append(f'{where}.key 缺失或无效')
            continue
        if key in keys:
            errors.append(f'{where}.key={key!r} 重复')
        keys.add(key)

        field_type = field.get('type', 'text')
        # schema 是插件作者手写的 Python 值：type 写成 list/dict 时对
        # ALLOWED_SCHEMA_TYPES 求值不可哈希，后续 `in {'number', 'range'}` 同样会抛
        # TypeError。检查器必须在自己的输入上只报错、不中断；报完后把类型置空，
        # 让依赖具体类型的检查（default/min/max/options）不再对这些字段执行。
        if not isinstance(field_type, str):
            errors.append(f'{where}.type 必须是字符串，实际是 {type(field_type).__name__}')
            field_type = ''
        elif field_type not in ALLOWED_SCHEMA_TYPES:
            errors.append(f'{where}.type={field_type!r} 不在支持列表 {sorted(ALLOWED_SCHEMA_TYPES)}')
            field_type = ''

        if 'default' in field:
            default = field['default']
            if field_type == 'number' and not isinstance(default, (int, float)):
                errors.append(f'{where}.default 应为 number')
            if field_type == 'checkbox' and not isinstance(default, bool):
                errors.append(f'{where}.default 应为 bool')

        # "secret": True 让插件申请 Shell 文件防护（PluginBase.get_protected_paths）。
        # 必须是真正的 bool：写成 "false"/"no" 这类非空字符串是真值，会得到与作者
        # 意图相反的结论 —— 而"以为没开、其实开了"会把插件自己的媒体文件一起挡掉。
        if 'secret' in field and not isinstance(field['secret'], bool):
            errors.append(f'{where}.secret 应为 bool（true/false），实际是 {type(field["secret"]).__name__}')

        # "admin_only": True 让 Shell 在写设置时要求管理员主体（PluginBase.save_settings
        # / update_setting）。同样必须是 bool：非空字符串是真值，而 "false" 会让作者
        # 以为限权开了、其实没开。
        if 'admin_only' in field and not isinstance(field['admin_only'], bool):
            errors.append(f'{where}.admin_only 应为 bool（true/false），'
                          f'实际是 {type(field["admin_only"]).__name__}')

        # 凭据类键名却没申报 → 拦住。这条规则的价值在于"下一个插件不会再犯"：
        # 凭据值会落到 <config>/plugins/<name>.json，而该文件（或它所在的目录）可能
        # 正好落在某个插件的媒体根之内 —— 这是结构性的，靠 review 记得不住。
        if looks_like_secret_key(key) and field.get('secret') is not True:
            errors.append(
                f'{where}.key={key!r} 看起来是凭据类设置项，但没有声明 "secret": True —— '
                f'凭据会落到设置文件里，必须申请 Shell 文件防护'
                f'（见 docs/plugin-guide.md §7.2）。若它其实不是凭据，请改用不含 '
                f'token/secret/password 等词的键名'
            )

        if field_type in {'number', 'range'}:
            bounds = [field.get('min'), field.get('max')]
            for bound_name in ('min', 'max'):
                value = field.get(bound_name)
                if value is not None and not isinstance(value, (int, float)):
                    errors.append(f'{where}.{bound_name} 应为 number')
            if (all(isinstance(value, (int, float)) for value in bounds if value is not None)
                    and field.get('min') is not None and field.get('max') is not None
                    and field['min'] > field['max']):
                errors.append(f'{where}.min 不能大于 max')

        if field_type == 'select':
            options = field.get('options')
            if not isinstance(options, list) or not options:
                errors.append(f'{where}.options 必须是非空数组')
            else:
                values = []
                for option in options:
                    value = option.get('value') if isinstance(option, dict) else option
                    if not isinstance(value, str):
                        errors.append(f'{where}.options 中存在无效 value')
                    else:
                        values.append(value)
                if len(set(values)) != len(values):
                    errors.append(f'{where}.options 的 value 重复')
                if 'default' in field and field.get('default') not in values:
                    errors.append(f'{where}.default 不在 options 中')
    return errors


def _plugin_source_files(plugin_dir: Path, sub: str, suffixes: Tuple[str, ...]) -> List[Path]:
    root = plugin_dir / sub
    if not root.is_dir():
        return []
    return [path for path in sorted(root.rglob('*'))
            if path.is_file() and '__pycache__' not in path.parts
            and path.suffix.lower() in suffixes]


def _settings_api_trigger(schema, plugin_dir: Path) -> Tuple[str, str]:
    """这个插件为什么需要设置 API。返回 `(触发原因, 严重度)`，不需要时是 `('', '')`。

    两个触发条件，严重度不同 —— 判据是"用户会不会真的撞上失效"：

    - `error`：前端会出现设置弹窗（`openSettingsModal()` /
      `HostChannel.requestSettings()` / 直接 `Bridge.call('get_settings'|'save_settings')`）。
      弹窗会按 schema 画出控件、点保存必然失败，是确定的用户可见失效；
    - `warning`：只是后端声明了**可写**设置项（`type` 不是 `info`）。这可能是"设置只由
      外部/运行期写入，schema 仅用来声明默认值"的有意写法，但它也让"这些设置其实改不动"
      这件事浮出来（壳的设置弹窗是 `settings_schema` 唯一的界面消费方）。
    """
    for path in _plugin_source_files(plugin_dir, 'frontend', ('.js', '.html')):
        try:
            text = path.read_text(encoding='utf-8')
        except Exception:
            continue
        # 先去注释再匹配：说明"以前用过 openSettingsModal"这类注释不算会打开弹窗
        # （与 _check_frontend_ui 查 alert/confirm 用的是同一套手法）。
        if path.suffix.lower() == '.js':
            scan = _strip_js_comments(text)
        else:
            scan = UI_HTML_COMMENT_RE.sub(' ', text)
        if any(pattern.search(scan) for pattern in FRONTEND_SETTINGS_MODAL_RES):
            return f'前端 {path.relative_to(plugin_dir).as_posix()} 会打开壳的设置弹窗', 'error'
    if isinstance(schema, list):
        for item in schema:
            if isinstance(item, dict) and item.get('key') and item.get('type') != 'info':
                return 'settings_schema 里声明了可写设置项', 'warning'
    return '', ''


def _check_settings_api(plugin_dir: Path, schema) -> Tuple[List[str], List[str]]:
    """会用到设置弹窗的插件，必须在 `register_api()` 里登记设置 API（返回 errors, warnings）。

    为什么必须由门禁拦：漏登记不报错，只表现为"设置面板打开后每个字段都是默认值、
    点保存提示保存失败"，而 schema、掩码、变更回调这些代码看起来全对 —— 2026-09 的
    image-cleaner 与 group-mesh 就这样漏了（`/api/<插件>__get_settings` 实测 HTTP 404），
    连续三个提交的验证都没发现。判定按后端**键名**做静态检查（与其他登记表检查同一
    手法）：`register_api()` 需要实例才能调用，而检查器只加载类。
    """
    trigger, severity = _settings_api_trigger(schema, plugin_dir)
    if not trigger:
        return [], []
    declared: set = set()
    for path in _plugin_source_files(plugin_dir, 'backend', ('.py',)):
        try:
            text = path.read_text(encoding='utf-8')
        except Exception:
            continue
        declared.update(SETTINGS_API_KEY_DECL_RE.findall(text))
    missing = [key for key in SETTINGS_API_KEYS if key not in declared]
    if not missing:
        return [], []
    message = (
        f'register_api() 未登记 {"、".join(missing)}（{trigger}）：壳的设置弹窗走 '
        f'`Bridge.call(\'get_settings\')` / `Bridge.call(\'save_settings\')`，'
        f'即 POST /api/<插件>__<方法>，而 PluginManager 只额外登记 get_settings_schema；'
        f'漏登记时弹窗打得开、字段全是默认值、保存必然失败且无报错'
        f'（见 docs/plugin-guide.md §7.2 与 §3.2 的 register_api 示例）'
    )
    return ([message], []) if severity == 'error' else ([], [message])


# `def freshness_spec(` 的声明（后端参与统一刷新的唯一标志）
FRESHNESS_SPEC_DEF_RE = re.compile(r'def\s+freshness_spec\s*\(')
# 前端挂载统一「同步 / 校验」组件
FRESHNESS_MOUNT_RE = re.compile(r'\bFreshness\s*\.\s*mount\s*\(')
# mount({ plugin: '名字' }) —— 名字必须等于插件名
FRESHNESS_PLUGIN_ARG_RE = re.compile(r"""Freshness\s*\.\s*mount\s*\(\s*\{[^}]*?\bplugin\s*:\s*['"]([^'"]+)['"]""", re.DOTALL)
# 被动同步的**调用**形态：控件句柄的 `.autoSync(...)` 或模块级 `Freshness.sync(...)`。
# 只认带接收者的调用，于是"只定义未调用"（`function autoSync(...)` / `autoSync(...) {}`）
# 不会被当成触发；注释与字符串里的同名字样由 `_strip_js_noise` 先去掉。
FRESHNESS_AUTOSYNC_CALL_RE = re.compile(r'\.\s*autoSync\s*\(')
FRESHNESS_MODULE_SYNC_CALL_RE = re.compile(r'\bFreshness\s*\.\s*sync\s*\(')
# 壳挂载型还要在视图 / 作用域变化时再同步一次：`mount` 只覆盖首帧
FRESHNESS_VIEW_WATCH_RE = re.compile(
    r'watch\s*\(\s*\[\s*activeView\s*,\s*freshnessScope\s*\]')
# 壳渲染插件页面骨架的组件：统一刷新控件在这里挂载
SHELL_PLUGIN_CHROME = PROJECT_ROOT / 'shell' / 'frontend' / 'src' / 'components' / 'PluginChrome.vue'


def _strip_js_noise(text: str, *, keep_strings: bool = False) -> str:
    """去掉注释（JS 行/块、HTML）与（可选）字符串内容，用于"这段源码里有没有真的调用"。

    为什么要清洗：触发面检查原先直接在原始文本里找 `autoSync(`，于是下面三行都会被算成
    "已触发"——门禁绿着，界面却永远不更新：

        // ctl.autoSync(scope)
        const hint = 'ctl.autoSync(';
        const tip = `autoSync(scope)`;

    四类假接线里，注释 / 单双引号串 / 模板串三类靠清洗拦住；"只定义未调用"靠只认带
    接收者的调用拦住（见 `FRESHNESS_AUTOSYNC_CALL_RE`）。

    `keep_strings=True` 只去注释：`Freshness.mount({ plugin: '名字' })` 的名字在字符串里，
    比对插件名时不能把它抹掉。正则字面量不解析 —— 稳定的调用形态不会写成 `/autoSync\\(/`。
    """
    out: List[str] = []
    index = 0
    size = len(text)
    while index < size:
        char = text[index]
        pair = text[index:index + 2]
        if pair == '//':
            newline = text.find('\n', index)
            index = size if newline < 0 else newline
            continue
        if pair == '/*':
            end = text.find('*/', index + 2)
            index = size if end < 0 else end + 2
            out.append(' ')
            continue
        if text.startswith('<!--', index):
            end = text.find('-->', index + 4)
            index = size if end < 0 else end + 3
            out.append(' ')
            continue
        if char in '\'"`':
            cursor = index + 1
            while cursor < size:
                current = text[cursor]
                if current == '\\':
                    cursor += 2
                    continue
                if current == char:
                    cursor += 1
                    break
                cursor += 1
            out.append(text[index:cursor] if keep_strings else char + char)
            index = cursor
            continue
        out.append(char)
        index += 1
    return ''.join(out)


def _has_freshness_trigger(text: str) -> bool:
    """这段前端源码里有没有真的发起被动同步（只认调用形态，不看注释/字符串）。"""
    cleaned = _strip_js_noise(text)
    return bool(FRESHNESS_AUTOSYNC_CALL_RE.search(cleaned)
                or FRESHNESS_MODULE_SYNC_CALL_RE.search(cleaned))


def _check_shell_freshness_trigger(component: Path | None = None) -> List[str]:
    """壳挂载型统一刷新必须真的触发被动同步（返回 errors）。

    为什么必须在门禁里拦：`Freshness.mount(...)` 只做三件事 —— 渲染控件、读一次
    `system_freshness_state`、等用户点「校验」。**它自己不扫盘**：被动同步
    （`system_freshness_sync`）只有 `autoSync(scope)` 会发起。漏掉这一句时，
    控件、按钮、状态文案、后端端点全部正常，唯一的现象是"外部新增或删除的文件
    永远不出现在界面上，必须 Ctrl+F5 或重启"—— 每一处代码单独看都没问题。

    两处触发都要有：挂载后一次（首帧），以及视图 / 作用域变化时再各一次 ——
    后者是"切目录 / 从别的插件切回来能看到变化"的唯一入口。

    组件缺失（或没挂载）由 `_check_freshness_contract` 单独报，这里不重复。
    """
    path = Path(component) if component is not None else SHELL_PLUGIN_CHROME
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return []
    cleaned = _strip_js_noise(text)
    errors: List[str] = []
    if not FRESHNESS_AUTOSYNC_CALL_RE.search(cleaned):
        errors.append(
            '壳挂载的统一刷新控件没有 autoSync(...) 调用：Freshness.mount 只渲染控件并读一次'
            '状态，不发被动同步；缺这一句时外部新增/删除的文件永远不会出现在界面上'
            '（见 docs/plugin-guide.md「统一刷新（同步 / 校验）」）'
        )
    if not FRESHNESS_VIEW_WATCH_RE.search(cleaned):
        errors.append(
            '壳挂载的统一刷新只在挂载时同步一次，没有在视图 / 作用域变化时再同步：'
            '缺少 `watch([activeView, freshnessScope], ...)` 时，切目录或从别的插件切回来'
            '看不到外部变化（挂载只会跑首帧那一次）'
        )
    return errors


def _check_freshness_contract(plugin_dir: Path, name: str, *, shell_mounts: bool = False) -> List[str]:
    """统一刷新基建（同步 / 校验）的接线检查（返回 errors）。

    四个静默失败，读代码都看不出来：

    1. 后端声明了 `freshness_spec()`，前端却没有 `Freshness.mount(...)`：壳侧的引擎、
       指纹库、`system_freshness_*` 端点全都在，用户界面上却没有入口 —— 现象是
       "这个插件没有刷新功能"，而不是报错；
    2. 前端挂了组件但后端没声明 spec：按钮点下去只得到 `unsupported`，表现为
       "点了没反应"；
    3. `Freshness.mount({plugin: '...'})` 的名字与 manifest 不一致（复制粘贴留下的）：
       壳按名字找不到实例，同样是"点了没反应"。这条最值得拦，因为它跨后端/前端/清单
       三处，而三处各自看都对；
    4. 控件挂上了却没有任何被动同步调用（`.autoSync(...)` / `Freshness.sync(...)`）：
       mount 只渲染控件并读一次状态、不扫盘，于是"外部变化永远看不见"。这条只有自绘型
       在这里查 —— 壳挂载型由 `_check_shell_freshness_trigger` 统一查一次
       （`PluginChrome.vue` 是壳的一份，按插件重复报同一句话没有信息量）。

    声明了 `frontend.chrome.freshness` 的插件由壳的 PluginChrome 挂载组件，
    此时不再要求插件自己的前端出现 `Freshness.mount`，也不能两边都没有。
    """
    errors: List[str] = []
    backend_declared = False
    for path in _plugin_source_files(plugin_dir, 'backend', ('.py',)):
        try:
            text = path.read_text(encoding='utf-8')
        except Exception:
            continue
        if FRESHNESS_SPEC_DEF_RE.search(text):
            backend_declared = True
            break

    mount_names: List[str] = []
    mount_called = False
    trigger_called = False
    _css_files, html_files, js_files = _frontend_files(plugin_dir)
    for path in html_files + js_files:
        try:
            text = path.read_text(encoding='utf-8')
        except Exception:
            continue
        # 挂载与触发都必须是**代码**（注释掉的调用不算）；插件名在字符串里，单独保留。
        code_only = _strip_js_noise(text)
        if FRESHNESS_MOUNT_RE.search(code_only):
            mount_called = True
        if FRESHNESS_AUTOSYNC_CALL_RE.search(code_only) or FRESHNESS_MODULE_SYNC_CALL_RE.search(code_only):
            trigger_called = True
        mount_names.extend(FRESHNESS_PLUGIN_ARG_RE.findall(_strip_js_noise(text, keep_strings=True)))

    if shell_mounts:
        try:
            shell_text = SHELL_PLUGIN_CHROME.read_text(encoding='utf-8')
        except OSError:
            shell_text = ''
        if not FRESHNESS_MOUNT_RE.search(_strip_js_noise(shell_text)):
            errors.append(
                'manifest 声明了 frontend.chrome.freshness，但壳的 PluginChrome.vue '
                '没有 Freshness.mount(...)：接线断了'
            )

    if backend_declared and not mount_called and not shell_mounts:
        errors.append(
            'freshness_spec() 已声明但前端没有 Freshness.mount(...)：壳侧引擎与 '
            'system_freshness_* 端点都在，界面上却没有「校验」入口'
            '（见 docs/plugin-guide.md §3.4「统一刷新（同步 / 校验）」）'
        )
    if backend_declared and not shell_mounts and not trigger_called:
        errors.append(
            'freshness_spec() 已声明，但插件自己的前端没有发起被动同步'
            '（`.autoSync(...)` 或 `Freshness.sync(...)`）：Freshness.mount 只渲染控件并'
            '读一次状态，不扫盘；缺这一句时外部新增/删除的文件永远不会出现在界面上'
        )
    if mount_called and not backend_declared:
        errors.append(
            '前端挂了 Freshness.mount(...) 但后端没有 freshness_spec()：'
            '按钮点下去只会拿到 unsupported'
        )
    for got in mount_names:
        if got != name:
            errors.append(
                f'Freshness.mount 的 plugin={got!r} 与插件名 {name!r} 不一致：'
                f'壳按名字取引擎，不一致时表现为"点了没反应"'
            )
    return errors


def _load_backend_class(plugin_dir: Path, entry: str, class_name: str, lib_dirs=None):
    module_path = (plugin_dir / entry).resolve()
    module_name = f"cubby_spec_{re.sub(r'[^0-9A-Za-z_]', '_', plugin_dir.name)}"
    spec = importlib.util.spec_from_file_location(module_name, str(module_path))
    if spec is None or spec.loader is None:
        raise RuntimeError('无法为后端模块创建 importlib spec')
    module = importlib.util.module_from_spec(spec)

    # 与 PluginManager 一致：加载后端前把 manifest.libs 声明的目录加入 sys.path，
    # 否则 vendored 依赖（如 pixiv-sync 的 backend/libs）无法 import。
    added = []
    for raw_lib in lib_dirs or ['backend/libs']:
        try:
            lib_path = (plugin_dir / raw_lib).resolve()
            if not lib_path.is_relative_to(plugin_dir.resolve()) or not lib_path.is_dir():
                continue
        except Exception:
            continue
        sys.path.insert(0, str(lib_path))
        added.append(str(lib_path))

    try:
        spec.loader.exec_module(module)
        cls = getattr(module, class_name, None)
        if cls is None:
            raise RuntimeError(f'后端模块中不存在类 {class_name}')
        if not isinstance(cls, type):
            raise RuntimeError(f'{class_name} 不是类')
        from shell.backend.plugin_base import PluginBase

        if not issubclass(cls, PluginBase):
            raise RuntimeError(f'{class_name} 未继承 PluginBase')
        return cls
    finally:
        for lib_path in added:
            try:
                sys.path.remove(lib_path)
            except ValueError:
                pass


def _flatten_manifest_fields(data: dict) -> Dict[str, object]:
    """把 manifest 摊平成 {'frontend.route': ...} 形式的字段表（一层嵌套足够）。

    摊平键必须带上父键（`_parent_field()` 逐级回退），否则整块登记的表永远匹配不到：
    `runtime` 只在 DOC_ONLY_FIELDS 里登记为裸键，而摊平出来的是 runtime.kind /
    runtime.entry / runtime.venv ...，两表永不交集 —— 照 docs/plugin-guide.md §2.2
    写的 manifest 会拿到 6 条 error，而逐字段登记又会随字段增减反复过期。
    """
    flat: Dict[str, object] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            for sub_key, sub_value in value.items():
                flat[f'{key}.{sub_key}'] = sub_value
        else:
            flat[key] = value
    return flat


def _parent_field(field: str) -> str | None:
    """逐级回退父键：'runtime.kind' → 'runtime'，'a.b.c' → 'a.b' → 'a'。"""
    if '.' not in field:
        return None
    return field.rsplit('.', 1)[0]


def _check_reader_registry() -> List[str]:
    """自检登记表：登记的读取方片段必须真的还在源码里，否则表格就成了一纸空文。"""
    errors: List[str] = []
    for field, readers in sorted(RUNTIME_FIELD_READERS.items()):
        for rel, needle in readers:
            try:
                text = (PROJECT_ROOT / rel).read_text(encoding='utf-8')
            except OSError as exc:
                errors.append(f'字段登记表：读取方文件不可读 {rel}: {exc}')
                continue
            if needle not in text:
                errors.append(
                    f'字段登记表过期：manifest.{field} 登记的读取方'
                    f'{rel} 里已找不到 {needle!r}（改动了读取代码就要同步登记表）'
                )
    return errors


def _check_manifest_fields(data: dict, where: str) -> Tuple[List[str], List[str]]:
    """每个 manifest 字段都必须有读取方，或明确登记为"运行时无效果"。

    查表顺序：字段本身 → 逐级父键。
    - 登记为 RUNTIME_FIELD_READERS 的整块（如 `runtime`，实装后）一次命中，其子字段
      不再逐条判定；
    - 只被检查器消费的字段（CHECKER_ONLY_FIELDS）产出 warning：它能拦住作者写错，
      但运行时不会有任何效果，作者有权知道这一点；
    - 都没有则仍是 error —— 回退只在父键确有登记时生效，所以 `runtimeFoo`、`mystery`
      这类字段不会因为父键回退而被放过。
    """
    errors: List[str] = []
    warnings: List[str] = []
    for field in sorted(_flatten_manifest_fields(data)):
        if field in RUNTIME_FIELD_READERS:
            continue
        if field in CHECKER_ONLY_FIELDS:
            warnings.append(
                f'{where} manifest.{field} 该字段运行时无效果：'
                f'{CHECKER_ONLY_FIELDS[field]}，只有 tools/check_plugins.py 会读它'
            )
            continue
        if field in DOC_ONLY_FIELDS:
            warnings.append(
                f'{where} manifest.{field} 该字段运行时无效果：'
                f'{DOC_ONLY_FIELDS[field]}，开发指南必须同样写明'
            )
            continue
        matched = _match_registered_ancestor(field)
        if matched is not None:
            reason = CHECKER_ONLY_FIELDS.get(matched) or DOC_ONLY_FIELDS.get(matched)
            warnings.append(
                f'{where} manifest.{field} 该字段运行时无效果：'
                f'随 manifest.{matched} 整块登记，{reason}'
            )
            continue
        errors.append(
            f'{where} manifest.{field} 没有任何代码读取它：'
            f'要么在 tools/check_plugins.py 的 RUNTIME_FIELD_READERS 登记读取方，'
            f'要么登记进 CHECKER_ONLY_FIELDS / DOC_ONLY_FIELDS 并在开发指南里写明它不生效'
        )
    return errors, warnings


def _match_registered_ancestor(field: str) -> str | None:
    """返回 `field` 最近的一个"确已登记"的父键，没有则 None。

    只认确有登记（RUNTIME_FIELD_READERS / CHECKER_ONLY_FIELDS / DOC_ONLY_FIELDS）的
    祖先，不做无条件回退：否则 `frontend.typo` 这类拼错的子字段会被 `frontend.route`
    一类兄弟字段的父键兜住，门禁就形同虚设。
    """
    parent = _parent_field(field)
    while parent is not None:
        if (parent in RUNTIME_FIELD_READERS
                or parent in CHECKER_ONLY_FIELDS
                or parent in DOC_ONLY_FIELDS):
            return parent
        parent = _parent_field(parent)
    return None


def _check_backend_glyphs(plugin_dir: Path) -> List[str]:
    """插件后端源码的字形检查（返回 errors，消息不带 [插件名] 前缀）。

    后端只有一处会产出界面字形：扩展/位置声明的 `icon` 字段。它必须是壳图标集的
    `icon:<名字>`；写成 emoji 时壳按纯文本渲染，入口图标立刻与其余界面不一致。
    注释与文案同样不再出现 emoji 或符号字形 —— 界面位置改用文字描述。
    """
    errors: List[str] = []
    root = plugin_dir / 'backend'
    if not root.is_dir():
        return errors
    for path in sorted(root.rglob('*.py')):
        if '__pycache__' in path.parts:
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except Exception:
            continue
        rel = path.relative_to(plugin_dir).as_posix()
        for match in ICON_DECL_RE.finditer(text):
            value = match.group(1)
            if value.startswith('icon:'):
                continue
            line = text.count('\n', 0, match.start()) + 1
            errors.append(
                f'{rel}:{line} 后端声明的 icon={value!r} 不是壳图标集：'
                f'写 `icon:<名字>`（名字见 res/icons/icon_data.json）'
            )
        seen_glyph: Dict[str, int] = {}
        for glyph_re in UI_GLYPH_RES:
            for match in glyph_re.finditer(text):
                char = match.group(0)
                if char not in seen_glyph:
                    seen_glyph[char] = text.count('\n', 0, match.start()) + 1
        for char, line in sorted(seen_glyph.items(), key=lambda item: item[1]):
            errors.append(
                f'{rel}:{line} 出现图形化 emoji 或符号字形 {char}（U+{ord(char):04X}）：'
                f'界面图标走壳图标集（`icon:<名字>` / `Icons.html`），文案与注释用文字描述'
            )
    return errors


def check_plugins(plugins_dir: Path | None = None, load_backends: bool = True) -> Tuple[List[str], List[str]]:
    plugins_dir = Path(plugins_dir or DEFAULT_PLUGINS_DIR)
    errors: List[str] = []
    warnings: List[str] = []
    discovered: List[Tuple[Path, str, dict]] = []

    if not plugins_dir.exists():
        return [f'插件目录不存在: {plugins_dir}'], []

    errors.extend(_check_reader_registry())

    shell_version = parse_version(get_shell_version())
    routes: Dict[str, str] = {}

    for plugin_dir in sorted([p for p in plugins_dir.iterdir() if p.is_dir()], key=lambda p: p.name):
        folder_name = plugin_dir.name
        if folder_name.startswith('_'):
            continue
        where = f'[{folder_name}]'
        _, data, read_error = _read_manifest(plugin_dir)
        if read_error:
            errors.append(f'{where} {read_error}')
            continue
        assert data is not None

        field_errors, field_warnings = _check_manifest_fields(data, where)
        errors.extend(field_errors)
        warnings.extend(field_warnings)

        name = data.get('name')
        if not isinstance(name, str) or not PLUGIN_NAME_RE.fullmatch(name):
            errors.append(f'{where} manifest.name 缺失或不是合法的 slug: {name!r}')
        elif name != folder_name:
            errors.append(f'{where} manifest.name={name!r} 必须与目录名一致')

        if isinstance(data.get('version'), str):
            if not re.fullmatch(r'\d+\.\d+\.\d+', data['version']):
                errors.append(f'{where} manifest.version 建议使用 x.y.z 格式')
        else:
            # 开发指南把它标为必填，这里就按必填校验（字段存在但不是字符串也算错）
            errors.append(f'{where} manifest.version 必填且必须是 x.y.z 字符串')

        # manifest.icon 缺省时壳回落到 `icon:package`（RUNTIME_FIELD_READERS），
        # 因此这里只拦"给了值但不是图标集名字"的写法。
        icon_value = data.get('icon')
        if isinstance(icon_value, str) and icon_value.strip() and not icon_value.strip().startswith('icon:'):
            errors.append(
                f'{where} manifest.icon={icon_value!r} 不是壳图标集：写 `icon:<名字>`'
                f'（名字见 res/icons/icon_data.json）'
            )

        frontend = data.get('frontend')
        if not isinstance(frontend, dict):
            errors.append(f'{where} frontend 缺失或不是对象')
            frontend = {}
        route = frontend.get('route')
        if not isinstance(route, str) or not route.strip().startswith('/'):
            errors.append(f'{where} frontend.route 缺失或必须以 / 开头')
        else:
            route = route.strip()
            if route in RESERVED_ROUTES:
                errors.append(f'{where} frontend.route={route} 是保留路由')
            elif route in routes:
                errors.append(f'{where} frontend.route={route} 与插件 {routes[route]} 重复')
            else:
                routes[route] = name if isinstance(name, str) else folder_name
        frontend_entry = frontend.get('entry') if isinstance(frontend, dict) else None
        if not isinstance(frontend_entry, str) or not frontend_entry.strip():
            errors.append(f'{where} frontend.entry 缺失或无效')
        elif not _entry_is_safe(plugin_dir, frontend_entry):
            errors.append(f'{where} frontend.entry 不存在或越界: {frontend_entry}')
        else:
            errors.extend(f'[{folder_name}] {error}' for error in _check_frontend_assets(plugin_dir, frontend_entry))
        chrome_decl = frontend.get('chrome')
        errors.extend(f'[{folder_name}] {error}'
                      for error in _check_chrome_schema(frontend, where))

        # 前端 UI 契约：与入口是否存在无关，独立扫 frontend/ 下的 css/html/js
        ui_errors, ui_warnings = _check_frontend_ui(plugin_dir)
        errors.extend(f'[{folder_name}] {error}' for error in ui_errors)
        warnings.extend(f'[{folder_name}] {warning}' for warning in ui_warnings)

        # 后端字形与图标声明：扩展/位置入口的 icon 也必须走壳图标集
        errors.extend(f'[{folder_name}] {error}' for error in _check_backend_glyphs(plugin_dir))

        # 统一刷新基建的接线：spec 与 Freshness.mount(...) 必须同时存在且插件名一致
        errors.extend(f'[{folder_name}] {error}'
                      for error in _check_freshness_contract(
                          plugin_dir, folder_name,
                          shell_mounts=isinstance(chrome_decl, dict)
                          and bool(chrome_decl.get('freshness'))))


        backend = data.get('backend')
        if not isinstance(backend, dict):
            errors.append(f'{where} backend 缺失或不是对象')
            backend = {}
        backend_entry = backend.get('entry') if isinstance(backend, dict) else None
        class_name = backend.get('class') if isinstance(backend, dict) else None
        if not isinstance(backend_entry, str) or not backend_entry.strip():
            errors.append(f'{where} backend.entry 缺失或无效')
        elif not _entry_is_safe(plugin_dir, backend_entry):
            errors.append(f'{where} backend.entry 不存在或越界: {backend_entry}')
        if not isinstance(class_name, str) or not class_name.strip():
            errors.append(f'{where} backend.class 缺失或无效')

        dependencies = data.get('dependencies', [])
        if not isinstance(dependencies, list) or not all(isinstance(dep, str) and dep for dep in dependencies):
            errors.append(f'{where} dependencies 必须是字符串数组')
            dependencies = []

        min_shell = data.get('minShellVersion')
        if min_shell is not None:
            if not isinstance(min_shell, str):
                errors.append(f'{where} minShellVersion 必须是字符串')
            elif parse_version(min_shell) > shell_version:
                errors.append(
                    f'{where} minShellVersion={min_shell} 高于当前 shell 版本 {get_shell_version()}'
                )

        if (plugin_dir / 'settings.json').exists():
            errors.append(f'{where} 插件目录残留 settings.json，应迁移到 SettingsStore')
        for py_file in plugin_dir.rglob('*.py'):
            try:
                code = py_file.read_text(encoding='utf-8')
            except Exception:
                continue
            for marker in LEGACY_SETTINGS_MARKERS:
                if marker in code:
                    errors.append(f'{where} {py_file.name} 仍包含旧设置文件代码标记 {marker!r}')
                    break
            if LOCAL_SIBLING_LOADER_MARKER in code:
                errors.append(f'{where} {py_file.name} 不应自定义 _load_sibling，请使用 shell.backend.plugin_utils.load_sibling')


        # kind 的"尚未实装"告警由 CHECKER_ONLY_FIELDS 统一产出（见 _check_manifest_fields），
        # 这里不再重复一条同义警告。
        if data.get('permissions'):
            warnings.append(
                f'{where} permissions 声明当前仅记录、尚未强制执行'
            )

        if isinstance(name, str) and PLUGIN_NAME_RE.fullmatch(name) and name == folder_name:
            discovered.append((plugin_dir, name, data))

    # 壳挂载型的触发面只检查一次（组件是壳的一份，按插件重复报同一句话没有信息量）。
    shell_freshness_used = False
    for _plugin_dir, _name, data in discovered:
        frontend = data.get('frontend')
        chrome = frontend.get('chrome') if isinstance(frontend, dict) else None
        if isinstance(chrome, dict) and chrome.get('freshness'):
            shell_freshness_used = True
            break
    if shell_freshness_used:
        errors.extend(_check_shell_freshness_trigger())

    plugin_names = {name for _, name, _ in discovered}
    for _plugin_dir, name, data in discovered:
        where = f'[{name}]'
        for dep in data.get('dependencies', []):
            if dep == name:
                errors.append(f'{where} dependencies 不能依赖自身: {dep!r}')
            elif dep not in plugin_names:
                errors.append(f'{where} 依赖的插件不存在: {dep!r}')

    if load_backends:
        for plugin_dir, name, data in discovered:
            where = f'[{name}]'
            backend = data.get('backend', {})
            entry = backend.get('entry')
            class_name = backend.get('class')
            if not isinstance(entry, str) or not isinstance(class_name, str):
                continue
            if not _entry_is_safe(plugin_dir, entry):
                continue
            try:
                cls = _load_backend_class(
                    plugin_dir, entry, class_name, data.get('libs')
                )
            except Exception as exc:
                errors.append(f'{where} 后端加载失败: {exc}')
                continue
            for error in _check_schema(cls):
                errors.append(f'{where} {error}')
            api_errors, api_warnings = _check_settings_api(
                plugin_dir, getattr(cls, 'settings_schema', None))
            errors.extend(f'{where} {error}' for error in api_errors)
            warnings.extend(f'{where} {warning}' for warning in api_warnings)
            if not callable(getattr(cls, 'register_api', None)):
                errors.append(f'{where} 后端类缺少 register_api 方法')

    # 附属插件按实例取宿主成员：名字必须真的存在于宿主实例上（AST 判定，不导入插件）。
    plugin_index = {name: (plugin_dir, data) for plugin_dir, name, data in discovered}
    for plugin_dir, name, data in discovered:
        where = f'[{name}]'
        errors.extend(
            f'{where} {message}'
            for message in _check_companion_host_contract(plugin_dir, data, plugin_index))

    return errors, warnings


# ===== 附属插件 ↔ 宿主成员契约（AST 判定，不导入插件）=====
# 真实事故（image-viewer 组件化时）：`delete_files` / `list_roots` 的实现搬进了组件，宿主
# 实例上就没有这两个成员了；而 image-cleaner 是按实例取的（`host.delete_files(...)` 与
# `getattr(host, 'list_roots')`）。这类漏掉**不报错**：`getattr` 带默认值，于是静默退回单根，
# 表现只是"额外图库里的文件不参与扫描"。所以在这里静态核对：附属插件按实例取到的宿主成员名，
# 必须出现在宿主的 `register_api` 键、宿主入口里定义的函数/类属性、或 `PluginBase` 的成员里。
HOST_LOOKUP = 'get_dependency'


def _parse_python(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding='utf-8'))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None


def _plugin_base_members() -> set[str]:
    """`PluginBase` 上按实例可用的成员名：方法、property、类属性、`self.x` 赋值。"""
    tree = _parse_python(PROJECT_ROOT / 'shell' / 'backend' / 'plugin_base.py')
    members: set[str] = set()
    if tree is None:
        return members
    for cls in (node for node in ast.walk(tree)
                if isinstance(node, ast.ClassDef) and node.name == 'PluginBase'):
        for stmt in cls.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                members.add(stmt.name)
            elif isinstance(stmt, ast.Assign):
                members.update(t.id for t in stmt.targets if isinstance(t, ast.Name))
        for node in ast.walk(cls):
            if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                    and isinstance(node.value, ast.Name) and node.value.id == 'self'):
                members.add(node.attr)
    return members


def _host_instance_surface(entry_path: Path) -> set[str]:
    """宿主按实例暴露的成员：入口定义的函数/类属性、`register_api` 的键、`PluginBase` 成员。"""
    surface = _plugin_base_members()
    tree = _parse_python(entry_path)
    if tree is None:
        return surface
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            surface.add(node.name)
        elif isinstance(node, ast.ClassDef):
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    surface.update(t.id for t in stmt.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
            for key in node.value.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    surface.add(key.value)
    return surface


def _is_host_expr(node: ast.AST | None, host_attrs: set[str],
                  host_routines: set[str], aliases: set[str]) -> bool:
    """这个表达式是否代表"宿主实例"。"""
    if node is None:
        return False
    if isinstance(node, ast.Attribute):
        return (isinstance(node.value, ast.Name) and node.value.id == 'self'
                and node.attr in host_attrs)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        func = node.func
        return (isinstance(func.value, ast.Name) and func.value.id == 'self'
                and func.attr in host_routines)
    return isinstance(node, ast.Name) and node.id in aliases


def _host_member_accesses(tree: ast.Module) -> list[tuple[str, int]]:
    """附属插件里"从宿主实例上取成员"的 (名字, 行号)。"""
    host_attrs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Attribute) and func.attr == HOST_LOOKUP:
                for target in node.targets:
                    if (isinstance(target, ast.Attribute)
                            and isinstance(target.value, ast.Name)
                            and target.value.id == 'self'):
                        host_attrs.add(target.attr)
    host_routines = {
        node.name for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(isinstance(inner, ast.Return)
                and _is_host_expr(inner.value, host_attrs, set(), set())
                for inner in ast.walk(node))
    }
    # 局部别名（`host = self._get_host()`）可能需要多轮才能追平链式赋值。
    aliases: set[str] = set()
    for _ in range(4):
        found = {
            target.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and _is_host_expr(node.value, host_attrs, host_routines, aliases)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        if found <= aliases:
            break
        aliases |= found

    accesses: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute)
                and _is_host_expr(node.value, host_attrs, host_routines, aliases)):
            accesses.append((node.attr, node.lineno))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == 'getattr' and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
                and _is_host_expr(node.args[0], host_attrs, host_routines, aliases)):
            accesses.append((node.args[1].value, node.lineno))
    return accesses


def _rel_path(path: Path) -> str:
    """消息里一律用仓库相对路径；不在仓库内（用例临时目录）时退回原样。"""
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _check_companion_host_contract(
    plugin_dir: Path,
    data: dict,
    plugin_index: Dict[str, Tuple[Path, dict]],
) -> List[str]:
    """声明了 dependencies 的插件，按实例取到的宿主成员必须真的存在。"""
    problems: List[str] = []
    dependencies = data.get('dependencies')
    if not isinstance(dependencies, list):
        return problems
    for dep in dependencies:
        host = plugin_index.get(dep)
        if host is None:
            continue
        host_dir, host_data = host
        backend = host_data.get('backend') or {}
        entry = backend.get('entry') if isinstance(backend, dict) else None
        if not isinstance(entry, str):
            continue
        surface = _host_instance_surface(host_dir / entry)
        if not surface:
            continue
        for py_file in sorted((plugin_dir / 'backend').rglob('*.py')):
            tree = _parse_python(py_file)
            if tree is None:
                continue
            for member, lineno in _host_member_accesses(tree):
                if member in surface:
                    continue
                problems.append(
                    f'{_rel_path(py_file)} 第 {lineno} 行按实例从宿主 '
                    f'{dep} 取了 {member}，但宿主没有按实例暴露它（register_api 键 / 入口定义'
                    f'的成员 / PluginBase 成员里都没有）：这类漏掉不报错，只会静默退化。'
                    f'要么在宿主入口补一行委派，要么改用宿主已暴露的成员')
    return problems


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='校验 Cubby 插件是否符合 manifest/代码规范')
    parser.add_argument('--plugins-dir', type=Path, default=DEFAULT_PLUGINS_DIR)
    parser.add_argument('--no-load', action='store_true', help='只做静态检查，不导入插件后端')
    args = parser.parse_args(list(argv) if argv is not None else None)

    errors, warnings = check_plugins(args.plugins_dir, load_backends=not args.no_load)
    for warning in warnings:
        print(f'[warning] {warning}')
    for error in errors:
        print(f'[error] {error}')
    if errors:
        print(f'check_plugins: {len(errors)} 个错误, {len(warnings)} 个警告')
        return 1
    print(f'check_plugins: OK ({len(warnings)} 个警告)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
