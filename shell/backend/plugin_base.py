'''
Copyright 2026 Flotiarenor

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
'''

from __future__ import annotations

import logging
import math
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Dict, List, Optional, Tuple

from shell.backend.principal import PrincipalContext
from shell.backend.principal import current_principal as _current_principal
from shell.backend.principal import require_principal as _require_principal
from shell.backend.protected_paths import is_protected

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from shell.backend.plugin_manager import PluginManager
    from shell.backend.settings_store import SettingsStore

# 设置项 schema 的字段类型：text / number / range / select / checkbox / textarea / directory
#   directory：目录列表（主要/额外 + 浏览…），由 Shell 共享组件 window.FolderPicker
#   渲染（shell/frontend/public/shell/folder-picker.js，与 image-viewer 同一份实现）；
#   值仍是字符串（multi 字段换行分隔），插件侧不用写代码，见 docs/plugin-guide.md §7.2
# 每个设置项示例：
#   {"key": "per_page", "label": "每页数量", "type": "number",
#    "default": 40, "min": 1, "max": 500, "help": "说明文字"}
#   {"key": "sort_by", "label": "排序方式", "type": "select",
#    "options": [{"label": "修改时间", "value": "mtime"}, {"label": "文件名", "value": "name"}]}
# 可选字段：
#   "help": "..."      — 设置面板悬浮提示
#   "min"/"max"        — number / range 的取值范围，在 save_settings 里校验（写盘前）
#   "secret": True     — 凭据类设置项。两件事一起生效：
#                        ① get_settings() 对外返回掩码（本方法会经 register_api
#                           直接暴露给 HTTP，返回明文等于把凭据交给任何同源脚本）；
#                        ② 该插件的设置文件不参与文件服务
#                           （PluginBase.get_protected_paths）。
#                        写入语义：键缺失或掩码 = 不改动；空字符串 = 清除；
#                        其它非空值 = 覆盖。见 save_settings()。
#                        见 docs/plugin-guide.md §7.2
#
# 注意：adapter_* 方法目前处于规划阶段，
# 尚未在本基类实现；adapter_process.py 也不应提前引入。

# 凭据类设置项对外返回时的掩码。选一个用户不会真的输入、且一眼能看出是占位符的
# 值：前端把 get_settings() 的结果回填进输入框后，用户看到它就知道"已配置，
# 但不明文显示"。把它原样提交回来表示"不改动"，见 save_settings()。
SECRET_MASK = '********'


def secret_keys(schema) -> set:
    """schema 里声明了 `"secret": True` 的设置键（凭据类）。"""
    return {
        str(item['key']) for item in (schema or [])
        if isinstance(item, dict) and item.get('secret') and item.get('key')
    }


def admin_only_keys(schema) -> set:
    """schema 里声明了 `"admin_only": True` 的设置键（改根、改端点一类）。

    为什么需要这个标记：文件路由的放行范围**就是**插件自己的根
    （`get_file_roots()` / `thumb_dir`），而根由设置项决定。于是"任何持令牌者都能改
    根"等价于"任何持令牌者都能读、删、移本机任意文件" —— 越权不在文件路由里，
    而在设置入口。判定必须发生在**写设置**这一步，且写在基类：插件会覆写
    `save_settings`（image-viewer 的 `save_folder`），只写在某个插件里
    等于把防护寄托在每个插件的实现细节上。

    标记的语义是"改动该键需要管理员主体"（`PrincipalContext.is_admin`）。
    没有主体的调用（用例、CLI、插件自身的运行期回写）不受限 —— 它们不经过网络，
    判据是凭据而不是"有没有主体"，与 principal.py 的三条硬约束一致。
    """
    return {
        str(item['key']) for item in (schema or [])
        if isinstance(item, dict) and item.get('admin_only') and item.get('key')
    }


def mask_secrets(schema, values):
    """把 schema 声明的凭据类键替换成 `SECRET_MASK`（非字典原样返回）。

    **Shell 侧也调用这个函数**（`PluginManager` 在把 `<插件>__get_settings` 与设置
    面板的返回值交给前端之前再掩一次）：插件可以覆写 `get_settings()`，
    基类的掩码就整个失效了（image-viewer / manga-library 都覆写了）。掩码只写在
    基类等于把"不泄露凭据"寄托在每个插件的实现细节上。
    """
    if not isinstance(values, dict):
        return values
    keys = secret_keys(schema)
    if not keys:
        return values
    masked = dict(values)
    for key in keys:
        if masked.get(key):
            masked[key] = SECRET_MASK
    return masked


def _setting_bound(item: Dict[str, Any], name: str) -> int | float | None:
    """schema 里的 min/max；缺失或不是有限数字时视为没有该边界。"""
    value = item.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(float(value)) else None
    except (OverflowError, ValueError):
        return None


def parse_setting_number(value: Any) -> int | float | None:
    """把前端提交的值收敛成有限数字；接受数字与数字字符串（兼容旧调用）。

    公开 API：插件在自己的按目录/运行期设置校验里复用它，归一化口径与
    `save_settings` 相同（image-viewer 的文件夹级保存即如此）。

    布尔值不算数字：`True` 在 Python 里是 `int` 的子类，直接放行会把开关状态写进
    数值设置项。数字字符串归一成 int/float 后存盘，让 `setting()` 的读者不必再判类型。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number: int | float = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
        if number.is_integer() and not any(char in text for char in '.eE'):
            number = int(number)
    else:
        return None
    try:
        if not math.isfinite(float(number)):
            return None
    except (OverflowError, ValueError):
        return None
    return number


def _display_setting_value(value: Any) -> str:
    """错误文案里的取值：字符串带引号，其余用 str（截断过长内容）。"""
    text = repr(value) if isinstance(value, str) else str(value)
    return text if len(text) <= 60 else text[:57] + '...'


def validate_number_setting(item: Dict[str, Any], value: Any) -> tuple[str | None, int | float | None]:
    """按 schema 校验 number/range 的 min/max。

    返回 `(错误文案, 归一化后的值)`：合法时文案为 None，非法时值为 None。

    公开 API：插件自己的设置写入路径（如 image-viewer 的文件夹级保存）复用它，
    文案与判定标准因此与 `save_settings` 的字段级 `errors` 完全一致。
    """
    key = item.get('key')
    label = item.get('label') or key
    parsed = parse_setting_number(value)
    if parsed is None:
        return f'设置项 {key}（{label}）必须是数字（收到 {_display_setting_value(value)}）', None
    minimum = _setting_bound(item, 'min')
    maximum = _setting_bound(item, 'max')
    display = _display_setting_value(parsed)
    if minimum is not None and maximum is not None and not (minimum <= parsed <= maximum):
        return (
            f'设置项 {key}（{label}）必须在 {_display_setting_value(minimum)}–'
            f'{_display_setting_value(maximum)} 之间（收到 {display}）',
            None,
        )
    if minimum is not None and parsed < minimum:
        return (
            f'设置项 {key}（{label}）必须大于等于 {_display_setting_value(minimum)}'
            f'（收到 {display}）',
            None,
        )
    if maximum is not None and parsed > maximum:
        return (
            f'设置项 {key}（{label}）必须小于等于 {_display_setting_value(maximum)}'
            f'（收到 {display}）',
            None,
        )
    return None, parsed


class PluginBase(ABC):
    # 子类覆盖：声明该插件的统一设置项。
    # ClassVar 是必要的：它是类级共享的常量声明，不是每个实例各自持有的可变状态
    # （不加 ClassVar 会被 RUF012 判为"把可变对象当类属性默认值"的隐患）。
    settings_schema: ClassVar[List[Dict[str, Any]]] = []

    def __init__(self, manifest: dict, config: dict) -> None:
        self.manifest = manifest
        self.config = config
        self.name = manifest.get('name', 'unknown')
        # 由 PluginManager 注入
        self._settings_store: SettingsStore | None = None
        self._plugin_manager: PluginManager | None = getattr(self.__class__, '_plugin_manager', None)
        # PluginManager 在构造前预加载的已解决设置
        self._resolved_config: Dict[str, Any] = getattr(self.__class__, '_resolved_config', {})
        # thumb_dir 的显式覆盖值：None 表示"跟随 get_data_root()"（见 thumb_dir property）。
        # 必须在 __init__ 里显式初始化：image-viewer 的 get_data_root() 读 self.root_dir，
        # 而 self.thumb_dir 的 getter 会回落到 get_data_root() —— 不在构造期先建好这个
        # 字段，插件 __init__ 里首次访问 thumb_dir 就可能读到尚不存在的属性。
        self._thumb_dir_override: Path | None = None

    @abstractmethod
    def register_api(self) -> Dict[str, Callable]:
        pass

    def get_data_root(self) -> Path:
        """返回该插件使用的数据根目录，默认使用全局配置"""
        return Path(self.config['directories']['data_root']).resolve()

    def get_file_roots(self) -> List[Path]:
        """返回文件服务允许访问的根目录列表。

        需要跨多个媒体目录提供文件的插件（如 media-player）可覆写本方法，
        返回所有已配置的根目录。`/files/` 路由会依次进行路径安全检查。
        """
        return [self.get_data_root()]

    def get_cache_dir(self) -> Path:
        """本插件的缓存目录（默认 `数据根/.cache/<插件名>`）。

        统一落点，理由与 `thumb_dir` 相同：由壳给出唯一的派生路径，插件不再各拼
        一份（现状里 image-cleaner 用 `<宿主根>/.cache/image-cleaner`、media-player
        用 `<根>/.cache`、pixiv-sync 用 `<根>/.cache/pixiv-sync`，还出现过
        "换根后两类缓存写向不同目录"）。需要把缓存并进自己的既有目录的插件可覆写。

        **不要**把凭据类文件放这里：`get_protected_paths()` 若要保护它，必须显式申报。
        """
        return self.get_data_root() / '.cache' / (self.name or 'plugin')

    def resolve_file_path(self, rel_path: str) -> Path | None:
        """把 `/file?plugin=X&path=<相对路径>` 的相对路径解释成本机物理路径。

        默认返回 `None`，表示"按老规矩办"：Shell 用 `get_file_roots()[0]` 拼出路径。
        需要**虚拟路径**的插件（多根目录、命名空间前缀）可以覆写本方法，让 Shell
        按插件自己的映射去解析 —— 否则诸如 `__额外图库/作者B/图.jpg` 这种路径在
        第一根下根本不存在，表现就是"网格与缩略图正常，点开原图 404"。

        约束（Shell 侧执行，插件无法绕过）：

        - 返回值**必须**落在 `get_file_roots()` 的某一根之内，否则 403（与越界同一语义）；
        - 仍然先过受保护路径判定，插件申报的凭据文件即使被解析出来也返回 403；
        - 返回 `None`、抛异常或返回非 `Path` 时一律回退到默认解析，**不得**让整条
          路由 500（形状不可信的返回值由 Shell 归一化）。

        `/thumbs` 早就是这条契约（路径交给插件解释），本方法是 `/file` 与之对齐。
        """
        return None

    # ===== 受保护路径契约（插件"申请"、Shell 执行）=====
    #
    # 定位：插件**自己申报**哪些路径是敏感内容，Shell 在文件路由上无条件拒绝把
    # 它们端出去。申报是可选能力 —— 不申报的插件行为完全不变。
    #
    # 为什么需要"申报"这一步：文件路由的放行依据是插件自己给出的根
    # （get_file_roots / thumb_dir），而根可以由插件设置改写。于是"根一旦覆盖了
    # 某个凭据文件，凭据就落在合法范围内"是结构性的，Shell 无法靠猜来避免。
    # 唯一可靠的信息来源就是插件自己说清楚 —— 但它只说"是什么"，不说"怎么防"，
    # 执行点始终在 Shell，插件侧没有任何绕过或关闭防护的接口。
    #
    # 与"限制插件怎么写"的区别：这**不**约束插件读写哪些文件（插件后端与 Shell
    # 同进程，任何声明都拦不住它直接读文件）。它只保证"插件自己不想要的泄露，
    # Shell 保证不会发生"。

    def get_protected_paths(self) -> List[Path]:
        r"""申请 Shell 文件防护：返回不得被 `/file`、`/files`、`/thumbs` 返回的路径。

        默认实现：`settings_schema` 里任何一项声明了 `"secret": True` 时，返回本
        插件的统一设置文件（凭据就存在那里）。因此**常见情况下一行都不用写** ——
        只需给对应的设置项加 `"secret": True`。

        插件若把敏感内容放在别处（自己的令牌文件、cookie jar、加密密钥等），覆写
        本方法返回那些路径即可，Shell 侧无需改动：

            def get_protected_paths(self):
                return [*super().get_protected_paths(), self.get_cache_dir() / 'token.json']

        约束与注意事项：

        - 只应返回**本插件自己的数据根目录或 `<config>/plugins` 之下**的路径。
          Shell 会校验这一边界，越界的申报被忽略并记 warning（防误用：一个笔误
          不该把整个文件服务钉死）。
        - 声明**目录**表示"该目录及其下全部内容"都受保护。
        - **不要**声明 `get_data_root()` 这样的宽目录：媒体的数据根往往就是媒体根，
          一起挡掉会让本插件自己的封面/缩略图也 404。只声明凭据文件。
        - 被拒绝的请求返回 `403`（与越界访问同一语义），所以插件前端不需要为它写
          特殊处理 —— 与已有的"403 就显示占位图"路径自然衔接。
        - 这条防护同时作用于**写/删**：插件在 `delete_files` / `move_files` 这类
          不可逆操作前应调用 `self.is_protected_path(...)` 自查（Shell 拦不到
          `/api` 下的插件方法）。
        """
        if not any(isinstance(item, dict) and item.get('secret') for item in self.settings_schema):
            return []
        if self._settings_store is None:
            # 静默失效比没有防护更危险：凭据已声明 secret，却没有可申报的设置文件
            log.warning(f"[{self.name}] 声明了 secret 但没有设置存储，凭据防护未生效")
            return []
        try:
            return [self._settings_store.path_for(self.name)]
        except (TypeError, ValueError) as e:
            log.warning(f"[{self.name}] 无法解析设置文件路径，凭据防护未生效: {e}")
            return []

    # ===== 缩略图契约（Shell 的 /thumbs 路由消费）=====
    #
    # 这三个成员曾经只由 file_server.py 以 getattr 探针隐式定义，既不在本基类、
    # 也没有测试固定形状：宿主侧把 thumb_dir 改成方法就能让 /thumbs 整体 500
    # （探针拿到 bound method 是真值 → 跳过回退 → Path(bound_method) 抛 TypeError），
    # 而 Companion 插件（image-cleaner）代理的正是这些未声明成员。
    # 现在它们是显式契约：形状、默认值与优先级都在这里定义，file_server 直接调用，
    # 不再做鸭子类型探测。

    def get_thumb_data(self, rel_path: str) -> Optional[Tuple[bytes, str]]:
        """返回缩略图字节，供 `/thumbs` 路由直接响应。默认返回 None（本插件不提供）。

        返回 `(data, mime)` 二元组；返回 None 时 `/thumbs` 回退到 `thumb_dir` 散文件布局。
        **优先级：本方法命中优先，未命中或返回 None 时才使用 thumb_dir。** 因此
        media-player 这类"只覆写 get_thumb_data、不定义 thumb_dir"的插件行为不变。
        """
        return None

    @property
    def thumb_dir(self) -> Path:
        """缩略图散文件目录，默认 `数据根目录/.cache/thumbs`。

        只读 property（契约要求二者择一，这里选 property）：默认值与 get_data_root()
        的派生关系固定，不允许各插件各拼一份路径。需要换目录的插件改 get_data_root()；
        也兼容旧写法 `self.thumb_dir = <path>` —— 赋值意味着"就用这个目录"，读取始终
        走本 property，宿主与插件不会看到两个不同的路径（见 setter）。
        """
        if self._thumb_dir_override is not None:
            return self._thumb_dir_override
        return self.get_data_root() / '.cache' / 'thumbs'

    @thumb_dir.setter
    def thumb_dir(self, value: Path | str | None) -> None:
        # 兼容旧插件的 `self.thumb_dir = <path>` 写法：image-viewer 在 __init__ 与
        # 切换 root_dir 时都会赋值。值按"完整目录路径"理解（赋什么就读到什么），
        # 传 None 表示恢复默认派生（跟随 get_data_root()）。
        self._thumb_dir_override = Path(value).resolve() if value is not None else None

    def ensure_thumb(self, rel_path: str) -> None:  # noqa: B027 - 有意的非抽象空钩子
        """按需生成缩略图（`/thumbs` 找不到文件时调用）。默认什么都不做。

        插件可覆写为"现场生成并落盘"；返回值被忽略，生成失败不应抛异常。
        """

    def is_content_placeholder(self, path: Path | str) -> bool:
        r"""该路径是否"存在但内容还没真正取到本地"（`/file` 每次请求都会问一次）。

        为什么需要它，而不是只靠"文件不存在"来判断：**物化出来的占位文件是存在的**
        （0 字节）。实测踩到的正是这一点 —— `/file` 只在"文件不存在"时回调
        `ensure_file`，于是占位文件被当作正常文件直接返回，客户端拿到 200 + 0 字节，
        远端取回永远不会发生。所以调用方必须能区分"真的没有"与"有壳没内容"。

        返回 True 时 Shell 会接着调用 `ensure_file`。默认返回 False（内容都在本地）。

        实现约定：这个方法会在**每个** `/file` 请求上被调用，必须廉价（一次
        `stat` + 路径归属判断，别在这里做网络或全目录扫描）。
        """
        return False

    def ensure_file(self, path: Path | str) -> None:  # noqa: B027 - 有意的非抽象空钩子
        r"""按需把内容取到本地（`/file` 找不到文件时调用）。默认什么都不做。

        与 `ensure_thumb` 是同一形状的钩子，区别在于服务的路由不同：这个作用于
        `/file`（原图/媒体/任意文件），那个作用于 `/thumbs`。

        为什么需要它：插件的内容不必都在本地。group-mesh 这类"另一台机器上的库"
        的插件，把远端共享项**物化**成本地目录（目录结构与文件占位先落地，字节按需
        取回）—— 消费方插件扫描时看到的是真实目录，读到某个文件时由这里现取。
        没有这个钩子，"浏览远端目录"就只能做成插件私有的浏览界面，image-viewer /
        media-player 这些按"本地路径"工作的插件永远接不进来。

        实现约定：
          * `path` 是**已通过根校验与受保护判定**的绝对路径（Shell 先校验再回调，
            顺序与 `ensure_thumb` 一致）—— 插件不需要再判越界；
          * 放不进本地或取不到时**直接返回**，不要抛异常：调用方会继续走它自己的
            404 分支，异常只会把一个正常的"没有这个文件"变成 500；
          * 这个方法会在请求线程上被调用，实现方自己负责超时与限额（远端不可达时
            不能让请求线程无限等待）。
        """

    def get_dependency(self, name: str) -> PluginBase | None:
        """返回已加载依赖插件实例；未声明依赖或未加载时返回 None。"""
        dependencies = self.manifest.get('dependencies', []) or []
        if name not in dependencies:
            log.info(f"[{self.name}] 尝试访问未声明依赖的插件: {name}")
            return None
        if self._plugin_manager is None:
            return None
        return self._plugin_manager.get_plugin_instance(name)

    # ===== 主体上下文 =====

    def current_principal(self) -> Optional[PrincipalContext]:
        r"""本次调用的主体：**由壳注入**，无法被请求参数影响。

        壳在 `before_request` 里校验凭据并把主体写进 `ContextVar`
        （`shell/backend/principal.py`），因此本方法拿到的是"已验证的凭据对应
        的那个人"，而不是某个自称的 ID。没有主体时返回 `None`：

        * **后台线程**：`ContextVar` 不跨线程继承，插件自起的线程永远读不到主体
          —— 这是设计约束而不是缺陷（涉及主体的后台任务必须
          显式携带主体信息）。因此不要在后台任务里用本方法推断操作者。
        * CLI / 自检 / 直接调用插件实例：同样没有主体。

        需要"必须有主体"的地方请用 `require_principal()`：让拒绝发生在业务逻辑
        之前，而不是让 `None` 一路传下去被某处的 `or '本机'` 兜住。

        典型用法::

            def delete_folder(self, path):
                principal = self.require_principal()      # 无主体即拒绝
                if not principal.is_admin:
                    return {'success': False, 'error': '需要管理员权限'}
                ...
        """
        return _current_principal()

    def require_principal(self) -> PrincipalContext:
        """同上，但没有主体时抛 `PermissionError`（壳的 500 处理会转成错误响应）。"""
        return _require_principal()

    def get_extensions(self) -> List[dict]:
        """宿主前端可渲染的动作。默认空。"""
        return []

    def _default_settings(self) -> Dict[str, Any]:
        return {str(item["key"]): item.get("default") for item in self.settings_schema if item.get("key")}

    def _secret_keys(self) -> set:
        """schema 里声明了 `"secret": True` 的设置键（凭据类）。"""
        return secret_keys(self.settings_schema)

    def _admin_only_keys(self) -> set:
        """schema 里声明了 `"admin_only": True` 的设置键（改根、改端点一类）。"""
        return admin_only_keys(self.settings_schema)

    def _admin_denied_keys(self, keys) -> set:
        """本次写入里需要管理员、而当前主体角色不足的键集合。"""
        guarded = self._admin_only_keys() & {str(key) for key in keys}
        if not guarded:
            return set()
        principal = _current_principal()
        if principal is None or principal.is_admin:
            return set()
        return guarded

    def _admin_error_for(self, key: str) -> str:
        """单个键的越权文案；用于 `save_settings` 的字段级 `errors`。"""
        principal = _current_principal()
        if principal is None:
            return f'设置项 {key} 需要管理员权限'
        return (f'设置项 {key} 需要管理员权限'
                f'（当前主体 {principal.name!r} 的角色是 {principal.role}）')

    def _admin_denial(self, keys) -> Optional[str]:
        """本次写入是否因角色不足被拒：被拒时返回错误文案，放行时返回 None。

        判据是**当前主体**（`principal.py` 的受信注入），不是请求参数：
        `save_settings` / `update_setting` 的参数里出现什么都不影响结论。

        "没有主体"按放行处理，理由见 `admin_only_keys()`：HTTP 路径下主体必然存在
        （`file_server._require_token` 先鉴权再分发），没有主体的调用方是进程内的
        可信代码。真正需要"无主体即拒绝"的场景应直接在插件方法里调
        `require_principal()`。
        """
        denied = self._admin_denied_keys(keys)
        if not denied:
            return None
        return '；'.join(self._admin_error_for(key) for key in sorted(denied))

    def is_protected_path(self, path) -> bool:
        r"""该路径是否属于 Shell 的受保护清单（壳凭据 + 全插件申报）。

        供插件在**不可逆**操作（删除 / 移动 / 覆盖）之前自查：读路由由 Shell 拦，
        但 `/api/<插件>__<方法>` 里的删除移动是插件自己实现的，Shell 拦不到 ——
        不查就会绕过同一份清单（image-viewer 的 `delete_folder` 曾能删掉
        `<config>/plugins` 与 `auth_token.txt`，而"读"是挡住的）。

        判定实现与 Shell 的读路由共用 `shell/backend/protected_paths.py`
        （归一化 + samefile，见那里的说明）。**判定失败时返回 True**：这类操作
        不可逆，宁可拒绝也不能在异常路径上放行。
        """
        try:
            return is_protected(path, self._plugin_manager)
        except Exception as exc:
            log.warning(f"[{self.name}] 受保护路径判定失败，按受保护处理: {exc}")
            return True

    def _raw_settings(self) -> Dict[str, Any]:
        """未脱敏的设置（合并默认值）。

        **仅供内部使用**：变更检测与插件自身的凭据读取都走这里。对外的
        `get_settings()` 会把凭据类键替换成掩码 —— 两者不能混用，否则要么凭据
        泄露，要么每次保存都把凭据判成"已变更"。
        """
        stored = self._settings_store.get(self.name) if self._settings_store else {}
        return {**self._default_settings(), **stored}

    def get_settings(self) -> Dict[str, Any]:
        """从统一设置存储读取设置（合并默认值，凭据类键已脱敏）。

        **schema 里声明 `"secret": True` 的键在这里被替换成 `SECRET_MASK`。**
        这一步必须做在基类、而不是让各插件自己小心：本方法的返回值会经
        `register_api()` 直接暴露成 `POST /api/<插件>__get_settings`，而插件 iframe
        与壳同源 —— 返回明文就等于把长期凭据交给任何一段同源脚本，它也就绕开了
        "壳拒绝把设置文件当媒体资源返回"那层防护（直接问 API 即可）。

        掩码只在**值非空**时替换：未配置的凭据保持 schema 的 default（未声明时是
        None），前端据此显示"未配置"，不需要为脱敏另加一条协议（"是否已配置"另有
        token_configured 之类只读信号）。

        子类可覆盖，但必须调用 super() 以保证 on_settings_changed 检测正确；
        即便忘了调用，Shell 侧在 `<插件>__get_settings` 的出口还会再掩一次
        （`PluginManager`，见 `mask_secrets`），覆写不会造成明文泄露。
        """
        return mask_secrets(self.settings_schema, self._raw_settings())

    def get_settings_schema(self) -> List[Dict[str, Any]]:
        """壳设置弹窗读取字段声明的入口；默认返回静态 ``settings_schema``。

        需要动态选项的插件可覆写本方法（例如按当前运行的应用生成下拉候选项）；
        基类的读写校验仍使用类上的静态 ``settings_schema``。
        """
        return self.settings_schema

    def save_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        """按 `settings_schema` 校验、写入 SettingsStore、检测变更并通知插件。

        子类一般不需要覆盖此方法——覆盖 `on_settings_changed()` 即可响应设置变更。

        校验语义（全部在写盘前完成，任一项失败则整次调用不落盘）：
        - `number` / `range`：按 schema 的 `min` / `max` 校验；数字字符串会被归一成
          int/float，布尔值不算数字。`min` / `max` 缺失表示该侧不限。
        - `secret`：键缺失或值为 `SECRET_MASK` = 不改动；空字符串 = 清除（写入 ``''``）；
          其它非空值 = 覆盖。这样前端既能把 `get_settings()` 的掩码整体回传，
          也能通过清空输入框撤销凭据。
        - `admin_only`：仍按当前主体的角色判定；失败时逐键给出文案。

        失败返回值含可直接展示的 `error` 汇总与字段级 `errors`（`{设置键: 文案}`），
        供设置弹窗定位到具体输入框。
        """
        if not isinstance(settings, dict):
            return {"success": False, "error": "设置必须是字典"}

        # 变更检测必须用未脱敏的值：拿掩码与真值比较会把凭据每次都判成"已变更"，
        # 于是每次保存都触发 on_settings_changed（pixiv-sync 会据此重建客户端）。
        old = self._raw_settings()
        declared = [item for item in self.settings_schema if item.get('key')]
        # `type: "info"` 是只读信息行（值由 get_settings() 算出来给前端展示），不是可写设置：
        # 前端不会提交它，这里也不接受它 —— 否则一次手写的 /api 调用就能把展示用的键
        # （例如 image-cleaner 的根目录）写进设置文件。判据用 declared 而不是 allowed：
        # 只声明 info 字段的插件 allowed 为空，不能因此退回"什么键都收"。
        allowed = {item['key'] for item in declared if item.get('type') != 'info'}
        # 一律复制：不要与调用方传入的对象共享引用（下面会 pop / 归一化数值）
        clean = {k: v for k, v in settings.items() if k in allowed} if declared else dict(settings)

        # 掩码原样回传 = "不改动"。前端会把 get_settings() 的值回填进输入框再整体
        # 提交，若把掩码当新值写入，凭据就被静默覆盖成一串星号（用户下次同步时
        # 才发现要重新登录）。传空字符串仍然是"清除"——撤销凭据把输入框清空即可。
        for key in self._secret_keys():
            if clean.get(key) == SECRET_MASK:
                clean.pop(key)

        # 改根/改端点一类设置项需要管理员主体（见 admin_only_keys 的说明）。
        # 判定必须放在掩码回传处理**之后**：把掩码原样提交回来等于"不改动"，
        # 不该因此被判越权。数字越界与越权都先收集成字段级错误，再决定是否写盘。
        denied = self._admin_denied_keys(clean)
        errors: Dict[str, str] = {}
        for item in declared:
            key = item.get('key')
            if key is None or key not in clean:
                continue
            key_text = str(key)
            if key_text in denied:
                errors[key_text] = self._admin_error_for(key_text)
                continue
            if item.get('type') in ('number', 'range'):
                # 已生效的取值原样回传不因新校验被拒：设置面板总是整体提交，
                # 历史配置里可能有 schema 收紧前写下的越界值（例如 group-mesh 用
                # port=0 表示"由内核分配监听端口"）。只有"改成另一个非法值"才拒绝 —
                # 否则用户打开设置什么都不改也会保存失败。
                parsed = parse_setting_number(clean[key])
                old_parsed = parse_setting_number(old[key]) if key in old else None
                if parsed is not None and old_parsed is not None and parsed == old_parsed:
                    clean[key] = parsed
                    continue
                message, normalized = validate_number_setting(item, clean[key])
                if message:
                    errors[key_text] = message
                else:
                    clean[key] = normalized
        if errors:
            return {
                "success": False,
                "error": "；".join(errors.values()),
                "errors": errors,
            }

        if self._settings_store:
            try:
                # 必须"合并写入"而不是"整文件覆盖"：插件会用 update_setting() 把
                # 运行期状态（pixiv-sync 的 refresh_token、image-viewer 的 folders、
                # media-player 的 media_set_config 等）写进**同一个** JSON，这些键
                # 不在 settings_schema 里。整文件覆盖会让用户在设置面板点一次保存，
                # 就静默抹掉这些状态（不报错、无日志）——必须保留。
                merged = self._settings_store.update(self.name, clean)
            except Exception as e:
                return {"success": False, "error": f"保存失败: {e}"}
        else:
            merged = clean

        # 检测变更并通知插件：只上报本次提交涉及的键，但取值来自合并后的最终状态
        # （jsonify 之类的钩子可能补写额外键，旧实现同样会把它们算进 changed）。
        changed = set()
        for k in clean:
            new_val = merged.get(k)
            old_val = old.get(k)
            if isinstance(old_val, float) and isinstance(new_val, (int, float)):
                if abs(old_val - new_val) > 0.001:
                    changed.add(k)
            elif old_val != new_val:
                changed.add(k)
        for k in set(merged) - set(clean):
            if old.get(k) != merged[k]:
                changed.add(k)

        if changed:
            try:
                self.on_settings_changed(changed)
            except Exception as e:
                log.error(f"[{self.name}] on_settings_changed 异常: {e}")

        return {"success": True}

    def on_settings_changed(self, changed_keys: set) -> None:  # noqa: B027 - 可选钩子
        """设置变更时由 save_settings 自动调用。子类覆盖此方法以响应特定设置变更。

        示例:
            def on_settings_changed(self, changed_keys):
                if 'root_dir' in changed_keys:
                    self._reinit(self.setting('root_dir'))
        """

    def setting(self, key: str, default: Any = None) -> Any:
        """读取单个设置项。SettingsStore（运行时）→ _resolved_config（启动时预设）→ schema.default → 传入 default"""
        if self._settings_store:
            stored = self._settings_store.get(self.name)
            if key in stored:
                return stored[key]
        if key in self._resolved_config:
            return self._resolved_config[key]
        for item in self.settings_schema:
            if item.get('key') == key:
                return item.get('default')
        return default

    def update_setting(self, key: str, value: Any) -> bool:
        """更新单个设置项（保留其他设置不变），不校验 schema 以支持运行时状态持久化

        即使不校验 schema，**改根/改端点一类设置项仍然要过角色判定**：该键会经
        `update_setting` 落进与 `save_settings` 同一个 JSON，进程重启后由
        `setting()` 读回并生效 —— 绕过这一步等于绕过 `save_settings` 的限权。

        写入必须走 `SettingsStore.update()`：它把读-改-写收在**同一把插件锁**内，因此与
        前端的 `save_settings`（同样走 `update()`）并发时不会互相覆盖。先 `get()` 再
        `set()` 会把锁拆成两段，中间窗口内对方写入的键会被这里的整份内容覆盖掉 ——
        表现是运行期状态偶发丢失，且不报错、无日志。
        """
        denial = self._admin_denial([key])
        if denial:
            log.warning(f"[{self.name}] 拒绝写入设置项 {key!r}: {denial}")
            return False
        if self._settings_store:
            try:
                self._settings_store.update(self.name, {key: value})
                return True
            except Exception as e:
                # 不能静默返回 False：调用方通常只判真假，没有日志就只剩"状态没保存上"
                # 这一个现象，排障时无从下手。
                log.warning(f"[{self.name}] 写入设置项 {key!r} 失败: {e}")
                return False
        return False

    def clear_settings(self) -> Dict[str, Any]:
        """清空统一设置存储中的该插件设置"""
        if self._settings_store:
            self._settings_store.clear(self.name)
        return {"success": True}

    def freshness_spec(self) -> Optional[Dict[str, Any]]:
        """声明本插件的新鲜度规格（不声明 = 不参与统一的「同步 / 校验」）。

        返回 `None`（默认）以外的 dict 即接入壳的刷新基建：壳负责去抖、单飞、
        增量短路、幽灵清理、进度与状态展示，插件只回答三个问题——管哪些文件、
        怎么算指纹、哪些条目需要重活。字段与语义见 `shell/backend/freshness.py`
        与 `docs/plugin-guide.md` §3.4「统一刷新（同步 / 校验）」；规格里的
        `roots` 建议传可调用对象，这样设置变更后不用重建插件。
        """
        return None

    # on_load / on_unload 是**可选**钩子，因此刻意不加 @abstractmethod：
    # 插件只实现自己需要的那一个（只读插件没有收尾需求），强制实现反而会
    # 让最小插件多写两个空方法。
    def on_load(self) -> None:  # noqa: B027 - 有意的非抽象空钩子
        pass

    def on_unload(self) -> None:  # noqa: B027 - 有意的非抽象空钩子
        pass
