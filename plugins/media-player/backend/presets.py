"""均衡器预设的读写（内置只读目录 + 用户可写目录合并）。

无状态：内置预设目录与用户预设目录由入口按插件位置与可写数据目录注入，这里只负责
列出与保存。安装目录在冻结打包后可能是只读的，因此用户保存的预设一律写入可写目录，
同名时覆盖内置预设。

写文件名要把用户输入清洗成安全名字（只留字母数字与 `_- `，空名退回 `custom`）：
防止路径穿越变成任意路径写文件。
"""

import json
import logging
from pathlib import Path
from typing import Dict, List, Optional

from shell.backend.json_cache import write_json

log = logging.getLogger(__name__)

#: 预设文件名的长度上限（够区分自定义预设，又不至于撞上路径长度限制）。
NAME_MAX = 40
#: 清洗后为空时的兜底文件名。
FALLBACK_NAME = 'custom'


class EqPresets:
    """内置只读预设与用户可写预设的合并列出与保存。"""

    def __init__(self, builtin_dir: Path, user_dir: Optional[Path] = None) -> None:
        self._builtin_dir = Path(builtin_dir)
        self._user_dir = Path(user_dir) if user_dir is not None else self._builtin_dir

    @staticmethod
    def _load_dir(directory: Path) -> Dict[str, Dict]:
        loaded: Dict[str, Dict] = {}
        if not directory.exists():
            return loaded
        for path in sorted(directory.glob('*.json')):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(data, dict):
                    data['id'] = path.stem
                    loaded[path.stem] = data
            except Exception:
                pass
        return loaded

    def list_all(self) -> List[Dict]:
        merged = self._load_dir(self._builtin_dir)
        if self._user_dir != self._builtin_dir:
            merged.update(self._load_dir(self._user_dir))
        return [merged[key] for key in sorted(merged)]

    def save(self, name: str = '', bands: Optional[list] = None) -> dict:
        if not name or not bands:
            return {'success': False, 'error': '缺少参数'}
        safe_name = ''.join(char for char in name
                            if char.isalnum() or char in '_- ')[:NAME_MAX].strip().replace(' ', '_')
        if not safe_name:
            safe_name = FALLBACK_NAME
        target = self._user_dir / f'{safe_name}.json'
        try:
            ok = write_json(
                target,
                {'name': name, 'bands': bands},
                indent=2,
                create_parent=True,
            )
        except OSError as exc:
            log.warning('[MediaPlayer] 保存均衡器预设失败 %s: %s', target, exc)
            return {'success': False, 'error': f'保存失败: {exc}'}
        if not ok:
            log.warning('[MediaPlayer] 保存均衡器预设失败 %s', target)
            return {'success': False, 'error': '保存失败'}
        return {'success': True, 'id': safe_name, 'name': name, 'bands': bands}
