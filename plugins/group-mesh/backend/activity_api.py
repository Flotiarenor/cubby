"""group-mesh 活动探测 API：来源选择、外部显示格式与设置读写；仅本机展示，不跨设备分发。"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

from shell.groupmesh.activity import format_elapsed, probe_activity_candidates

_OUTER_TEMPLATE_TOKEN_RE = re.compile(r'\{name\}|\{time\}')


class ActivityApi:
    """组合候选来源（游戏 / 音乐软件 / 其他软件），按设置选择并渲染外部显示格式。"""

    def __init__(
        self,
        rules: Any,
        setting_getter: Callable[[str], Any],
        formats_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._rules = rules
        self._setting_getter = setting_getter
        self._formats_getter = formats_getter

    def get_self_activity(self, _opts: Any = None) -> Dict[str, Any]:
        return self._rules.run(self._snapshot)

    def auto_app_id(self) -> str:
        """当前自动规则会选中的来源 app_id；没有可展示项时返回空串。"""
        state = probe_activity_candidates()
        games = [item for item in (state.get('games') or []) if isinstance(item, dict)]
        music = [item for item in (state.get('music') or []) if isinstance(item, dict)]
        chosen = self._auto_choice(games, music)
        return str(chosen.get('app_id') or '') if chosen is not None else ''

    def source_options(self) -> List[Dict[str, Any]]:
        """设置下拉框的候选项：自动 → 游戏 → 音乐软件 → 其他软件；每项带上该来源的显示模板。"""
        state = probe_activity_candidates()
        formats = self._formats()
        games = [item for item in (state.get('games') or []) if isinstance(item, dict)]
        music = [item for item in (state.get('music') or []) if isinstance(item, dict)]
        auto_chosen = self._auto_choice(games, music)
        auto_id = str(auto_chosen.get('app_id') or '') if auto_chosen is not None else ''

        def option(value: str, label: str, source_id: str) -> Dict[str, Any]:
            return {
                'value': value,
                'label': label,
                'values': {'activity_custom_text': str(formats.get(source_id, '') or '') if source_id else ''},
            }

        options: List[Dict[str, Any]] = [option('auto', '自动（游戏优先）', auto_id)]
        seen = {'auto'}
        for key, verb in (('games', '正在玩 '), ('music', '正在听 '), ('apps', '正在用 ')):
            for item in state.get(key) or []:
                if not isinstance(item, dict):
                    continue
                value = str(item.get('app_id') or '')
                if not value or value in seen:
                    continue
                seen.add(value)
                options.append(option(value, verb + str(item.get('name') or value), value))
        saved = str(self._setting_getter('activity_source') or 'auto')
        if saved not in seen:
            options.append(option(saved, '已选择（当前未运行）', saved))
        return options

    def _formats(self) -> Dict[str, str]:
        """来源 app_id → 成员列表外侧显示模板；只跟随对应来源。"""
        raw = self._formats_getter() if self._formats_getter is not None else {}
        if not isinstance(raw, dict):
            return {}
        formats: Dict[str, str] = {}
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, str) and value.strip():
                formats[key] = value.strip()
        return formats

    def _format_target(self) -> str:
        source = str(self._setting_getter('activity_source') or 'auto')
        return self.auto_app_id() if source == 'auto' else source

    def get_settings_with_formats(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """设置弹窗回填：外部显示格式输入框显示当前所选来源已保存的模板。"""
        target = self._format_target()
        data['activity_custom_text'] = self._formats().get(target, '') if target else ''
        return data

    def apply_save(
        self,
        raw_settings: Any,
        save: Callable[[Any], Dict[str, Any]],
        update_formats: Callable[[Dict[str, str]], Any],
    ) -> Dict[str, Any]:
        """保存设置：按来源落盘显示模板；弹窗切换过的来源草稿（含清空删除）一并应用。"""
        data: Any = dict(raw_settings) if isinstance(raw_settings, dict) else raw_settings
        old_source = str(self._setting_getter('activity_source') or 'auto')
        new_source = str(data.get('activity_source', old_source) or 'auto') if isinstance(data, dict) else old_source
        text = data.get('activity_custom_text') if isinstance(data, dict) else None
        source_changed = isinstance(data, dict) and new_source != old_source
        pending: Any = data.pop('__option_drafts', None) if isinstance(data, dict) else None
        result = save(data)
        if not isinstance(result, dict) or not result.get('success'):
            return result
        formats = self._formats()
        if isinstance(pending, dict):
            touched = False
            for select_key, per_option in pending.items():
                if select_key != 'activity_source' or not isinstance(per_option, dict):
                    continue
                for option_value, updates in per_option.items():
                    target = str(option_value or '')
                    if target == 'auto':
                        target = self.auto_app_id()
                    if not target or not isinstance(updates, dict):
                        continue
                    if 'activity_custom_text' not in updates:
                        continue
                    draft_text = str(updates.get('activity_custom_text') or '').strip()[:80]
                    if draft_text:
                        formats[target] = draft_text
                    else:
                        formats.pop(target, None)
                    touched = True
            if touched:
                update_formats(formats)
        if not isinstance(text, str):
            return result
        if source_changed:
            # 弹窗打开时回填的是旧来源的模板；来源变了而模板未改时不要复制给新来源。
            old_target = old_source if old_source != 'auto' else self.auto_app_id()
            old_text = formats.get(old_target, '') if old_target else ''
            if text == old_text:
                return result
        target = new_source if new_source != 'auto' else self.auto_app_id()
        if not target:
            return result
        cleaned = text.strip()[:80]
        if cleaned:
            formats[target] = cleaned
        else:
            formats.pop(target, None)
        update_formats(formats)
        return result

    @staticmethod
    def _outer_text(activity: Dict[str, Any], formats: Dict[str, Any]) -> str:
        """渲染成员列表外侧显示的模板：{name} = 应用/歌曲名，{time} = 已持续时间。"""
        template = str(formats.get(str(activity.get('app_id') or '')) or '').strip()
        if not template:
            return ''
        name = str(activity.get('name') or '')
        if str(activity.get('kind') or '') == 'music':
            if activity.get('title'):
                name = str(activity['title']) + (
                    ' - ' + str(activity['artist']) if activity.get('artist') else ''
                )
            time_text = ''
        else:
            time_text = (
                format_elapsed(activity.get('elapsed_seconds'))
                if activity.get('elapsed_seconds') is not None else ''
            )

        def replace_token(match: re.Match[str]) -> str:
            if match.group(0) == '{name}':
                return name
            return time_text

        return _OUTER_TEMPLATE_TOKEN_RE.sub(replace_token, template).strip()

    def _snapshot(self) -> Dict[str, Any]:
        if not bool(self._setting_getter('activity_visible')):
            return {'success': True, 'supported': True, 'enabled': False, 'activity': None}
        state = probe_activity_candidates()
        games = [item for item in (state.get('games') or []) if isinstance(item, dict)]
        music = [item for item in (state.get('music') or []) if isinstance(item, dict)]
        apps = [item for item in (state.get('apps') or []) if isinstance(item, dict)]
        source = str(self._setting_getter('activity_source') or 'auto').strip() or 'auto'
        chosen: Optional[Dict[str, Any]] = None
        if source != 'auto':
            for bucket in (games, music, apps):
                for item in bucket:
                    if str(item.get('app_id') or '') == source:
                        chosen = dict(item)
                        break
                if chosen is not None:
                    break
            if chosen is not None and chosen.get('kind') == 'music' and not chosen.get('playing'):
                chosen = None
        if chosen is None:
            chosen = self._auto_choice(games, music)
        if chosen is not None:
            chosen = dict(chosen)
            chosen.pop('playing', None)
            chosen.pop('exe', None)
            outer = self._outer_text(chosen, self._formats())
            if outer:
                chosen['outer'] = outer
        payload: Dict[str, Any] = {
            'success': True,
            'supported': bool(state.get('supported')),
            'enabled': True,
            'activity': chosen,
        }
        if chosen is None:
            payload['suppressed'] = True
        return payload

    @staticmethod
    def _auto_choice(games: List[Dict[str, Any]], music: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if games:
            return dict(games[0])
        for item in music:
            if item.get('playing'):
                return dict(item)
        return None
