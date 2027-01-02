"""group-mesh 本机活动探测：Steam 路径启发式、清单解析与前台快照结构。"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.groupmesh import activity

_ACTIVITY_API_PATH = PROJECT_ROOT / 'plugins' / 'group-mesh' / 'backend' / 'activity_api.py'


def _load_activity_api():
    spec = importlib.util.spec_from_file_location('group_mesh_activity_api_test', _ACTIVITY_API_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_DEMO_APP_ID = 'app:' + hashlib.sha256('d:\\demo\\demo.exe'.encode('utf-8')).hexdigest()[:16]


class _Rules:
    @staticmethod
    def run(action):
        return action()

_MANIFEST = (
    '"AppState"\n'
    '{\n'
    '\t"appid"\t\t"730"\n'
    '\t"name"\t\t"Counter-Strike 2"\n'
    '\t"installdir"\t\t"Counter-Strike 2"\n'
    '}\n'
)


class SteamPathHeuristicTest(unittest.TestCase):
    def test_standard_steam_library_path(self) -> None:
        parsed = activity.parse_steam_exe_path(
            r'D:\SteamLibrary\steamapps\common\Counter-Strike 2\game\bin\win64\cs2.exe'
        )
        self.assertEqual(parsed, {
            'steamapps': r'D:\SteamLibrary\steamapps',
            'installdir': 'Counter-Strike 2',
        })

    def test_case_insensitive_and_forward_slashes(self) -> None:
        parsed = activity.parse_steam_exe_path(
            'd:/SteamLibrary/STEAMAPPS/Common/Demo Game/Game.exe'
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed['installdir'], 'Demo Game')
        self.assertEqual(parsed['steamapps'].lower(), r'd:\steamlibrary\steamapps')

    def test_non_steam_paths_are_rejected(self) -> None:
        for path in (
            r'C:\Program Files\Epic Games\Demo\Demo.exe',
            r'C:\Games\steamapps\downloads\Demo\Demo.exe',
            r'C:\Steam\steamapps\workshop\content\123\456\x.exe',
            r'C:\Windows\System32\notepad.exe',
            '',
        ):
            self.assertIsNone(activity.parse_steam_exe_path(path), path)


class MusicTitleTest(unittest.TestCase):
    def test_clean_music_title_keeps_song_and_strips_player_suffix(self) -> None:
        self.assertEqual(activity.clean_music_title('君がいる世界へ - 鹿乃'), '君がいる世界へ - 鹿乃')
        self.assertEqual(activity.clean_music_title('晴天 - 周杰伦 - QQ音乐'), '晴天 - 周杰伦')
        self.assertEqual(activity.clean_music_title('Song - 网易云音乐'), 'Song')
        self.assertEqual(activity.clean_music_title('Track - Apple Music'), 'Track')
        self.assertEqual(activity.clean_music_title(''), '')

    def test_format_elapsed_variants(self) -> None:
        self.assertEqual(activity.format_elapsed(3725), '1 小时 2 分')
        self.assertEqual(activity.format_elapsed(125), '2 分 5 秒')
        self.assertEqual(activity.format_elapsed(45), '45 秒')
        self.assertEqual(activity.format_elapsed(None), '')
        self.assertEqual(activity.format_elapsed('bad'), '')


class SteamManifestTest(unittest.TestCase):
    def test_parse_appmanifest_takes_top_level_fields(self) -> None:
        info = activity.parse_appmanifest(_MANIFEST)
        self.assertEqual(info['appid'], '730')
        self.assertEqual(info['name'], 'Counter-Strike 2')
        self.assertEqual(info['installdir'], 'Counter-Strike 2')

    def test_find_steam_game_matches_installdir_case_insensitively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            steamapps = Path(tmp) / 'steamapps'
            steamapps.mkdir()
            (steamapps / 'appmanifest_730.acf').write_text(_MANIFEST, encoding='utf-8')
            found = activity.find_steam_game(steamapps, 'counter-strike 2')
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(found['appid'], '730')
            self.assertEqual(found['name'], 'Counter-Strike 2')
            self.assertIsNone(activity.find_steam_game(steamapps, 'Something Else'))

    @unittest.skipUnless(sys.platform == 'win32', '需要 Windows 路径语义与真实临时目录')
    def test_detect_steam_game_reads_manifest_from_library(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / 'SteamLibrary'
            steamapps = library / 'steamapps'
            exe = steamapps / 'common' / 'Demo Game' / 'bin' / 'demo.exe'
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b'')
            demo_manifest = _MANIFEST.replace('Counter-Strike 2', 'Demo Game')
            (steamapps / 'appmanifest_730.acf').write_text(demo_manifest, encoding='utf-8')
            found = activity.detect_steam_game(str(exe))
            self.assertEqual(found, {
                'source': 'steam',
                'app_id': 'steam:730',
                'name': 'Demo Game',
            })

    @unittest.skipUnless(sys.platform == 'win32', '需要 Windows 路径语义与真实临时目录')
    def test_detect_steam_game_without_manifest_uses_installdir(self) -> None:
        found = activity.detect_steam_game(r'D:\SteamLibrary\steamapps\common\Demo Game\Demo.exe')
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found['name'], 'Demo Game')
        self.assertEqual(found['app_id'], 'steam:Demo Game')


class ForegroundProbeTest(unittest.TestCase):
    def test_probe_shape_and_privacy(self) -> None:
        result = activity.probe_foreground()
        self.assertTrue(result['success'])
        self.assertEqual(result['supported'], sys.platform == 'win32')
        if not result['supported']:
            self.assertIsNone(result['activity'])
            return
        node = result.get('activity')
        if node is None:
            if result.get('suppressed'):
                self.assertIs(result['suppressed'], True)
            return
        # 自动展示只包含识别到的 Steam 游戏；普通前台应用不会出现在快照里。
        self.assertEqual(node['kind'], 'game')
        self.assertEqual(node['source'], 'steam')
        self.assertTrue(node['app_id'].startswith('steam:'))
        for key in ('kind', 'source', 'app_id', 'name', 'started_at', 'elapsed_seconds', 'icon'):
            self.assertIn(key, node)
        self.assertNotIn('exe', node)
        self.assertIn(node['kind'], ('app', 'game'))
        self.assertGreaterEqual(node['elapsed_seconds'], 0)
        self.assertNotIn('window_title', node)
        if node['icon'] is not None:
            self.assertTrue(node['icon'].startswith('data:image/png;base64,'))

    def test_png_encoder_emits_valid_signature(self) -> None:
        png = activity.encode_png_rgba(2, 2, bytes([255, 0, 0, 255]) * 4)
        self.assertTrue(png.startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertIn(b'IHDR', png)
        self.assertIn(b'IEND', png)

    def test_app_exe_source_id_is_stable_short_hash(self) -> None:
        exe = r'D:\Demo\My Tool\demo.exe'
        first = activity._app_id_for_exe(exe)
        self.assertEqual(first, activity._app_id_for_exe(exe.upper()))
        self.assertRegex(first, r'^app:[0-9a-f]{16}$')
        self.assertNotIn('demo', first)


class ActivityApiSettingTest(unittest.TestCase):
    @staticmethod
    def _game() -> dict:
        return {
            'kind': 'game', 'app_id': 'steam:730', 'name': 'Demo Game',
            'icon': None, 'elapsed_seconds': 3725,
        }

    @staticmethod
    def _music(playing: bool = True) -> dict:
        return {
            'kind': 'music', 'app_id': 'music:cloudmusic.exe', 'name': '网易云音乐',
            'icon': None, 'playing': playing, 'title': 'Eutopia', 'artist': 'Yooh',
        }

    @staticmethod
    def _app() -> dict:
        return {
            'kind': 'app', 'app_id': _DEMO_APP_ID, 'name': 'Demo App',
            'icon': None, 'elapsed_seconds': 125,
        }

    def _api(
        self, module, *, games=None, music=None, apps=None, source='auto',
        formats=None, visible=True, called=None,
    ):
        state = {
            'success': True, 'supported': True,
            'games': games or [], 'music': music or [], 'apps': apps or [],
        }
        self.addCleanup(setattr, module, 'probe_activity_candidates', module.probe_activity_candidates)

        def probe():
            if called is not None:
                called.append(1)
            return state

        module.probe_activity_candidates = probe
        settings = {'activity_visible': visible, 'activity_source': source}
        return module.ActivityApi(
            _Rules(),
            setting_getter=lambda key: settings.get(key),
            formats_getter=lambda: formats or {},
        )

    def test_disabled_skips_probe_and_clears_activity(self) -> None:
        module = _load_activity_api()
        called: list = []
        api = self._api(module, games=[self._game()], called=called, visible=False)
        res = api.get_self_activity()
        self.assertEqual(res, {'success': True, 'supported': True, 'enabled': False, 'activity': None})
        self.assertEqual(called, [])

    def test_auto_prefers_game_then_playing_music(self) -> None:
        module = _load_activity_api()
        api = self._api(module, games=[self._game()], music=[self._music()])
        res = api.get_self_activity()
        self.assertEqual(res['activity']['kind'], 'game')
        api = self._api(module, music=[self._music()])
        res = api.get_self_activity()
        self.assertEqual(res['activity']['kind'], 'music')
        self.assertNotIn('playing', res['activity'])
        api = self._api(module, music=[self._music(playing=False)])
        self.assertIsNone(api.get_self_activity()['activity'])

    def test_selected_music_overrides_game_but_falls_back_when_paused(self) -> None:
        module = _load_activity_api()
        api = self._api(module, games=[self._game()], music=[self._music()], source='music:cloudmusic.exe')
        res = api.get_self_activity()
        self.assertEqual(res['activity']['kind'], 'music')
        api = self._api(module, games=[self._game()], music=[self._music(playing=False)], source='music:cloudmusic.exe')
        self.assertEqual(api.get_self_activity()['activity']['kind'], 'game')

    def test_selected_other_app_is_shown(self) -> None:
        module = _load_activity_api()
        api = self._api(module, games=[self._game()], apps=[self._app()], source=_DEMO_APP_ID)
        res = api.get_self_activity()
        self.assertEqual(res['activity']['kind'], 'app')
        self.assertEqual(res['activity']['name'], 'Demo App')

    def test_outer_format_follows_its_own_app_with_name_and_time(self) -> None:
        module = _load_activity_api()
        formats = {
            'steam:730': '爬塔{time}',
            _DEMO_APP_ID: '已和dsh讨论{time}',
            'music:cloudmusic.exe': '正在优雅地听{name}',
        }
        api = self._api(module, games=[self._game()], formats=formats)
        res = api.get_self_activity()
        self.assertEqual(res['activity']['kind'], 'game')
        self.assertEqual(res['activity']['outer'], '爬塔1 小时 2 分')
        self.assertNotIn('label', res['activity'])
        # 切到没有外部格式的音乐：不继承游戏的模板。
        api = self._api(module, games=[self._game()], music=[self._music()], source='music:cloudmusic.exe', formats={'steam:730': '爬塔{time}'})
        res = api.get_self_activity()
        self.assertEqual(res['activity']['kind'], 'music')
        self.assertNotIn('outer', res['activity'])
        # 音乐使用自己的格式：{name} 是“歌名 - 歌手”。
        api = self._api(module, games=[self._game()], music=[self._music()], source='music:cloudmusic.exe', formats=formats)
        self.assertEqual(api.get_self_activity()['activity']['outer'], '正在优雅地听Eutopia - Yooh')
        # 其他应用使用自己的格式：{time} 是已持续时间。
        api = self._api(module, games=[self._game()], apps=[self._app()], source=_DEMO_APP_ID, formats=formats)
        res = api.get_self_activity()
        self.assertEqual(res['activity']['outer'], '已和dsh讨论2 分 5 秒')
        # 换回游戏：自动重新套用游戏自己的模板。
        api = self._api(module, games=[self._game()], apps=[self._app()], source='steam:730', formats=formats)
        self.assertEqual(api.get_self_activity()['activity']['outer'], '爬塔1 小时 2 分')

    def test_source_options_order_games_music_apps_and_stale_saved(self) -> None:
        module = _load_activity_api()
        api = self._api(
            module, games=[self._game()], music=[self._music()], apps=[self._app()],
            source='steam:999',
            formats={'steam:730': '爬塔{time}', 'music:cloudmusic.exe': '正在优雅地听{name}'},
        )
        options = api.source_options()
        values = [item['value'] for item in options]
        self.assertEqual(values, ['auto', 'steam:730', 'music:cloudmusic.exe', _DEMO_APP_ID, 'steam:999'])
        self.assertEqual(options[1]['label'], '正在玩 Demo Game')
        self.assertEqual(options[2]['label'], '正在听 网易云音乐')
        self.assertEqual(options[4]['label'], '已选择（当前未运行）')
        # 选中选项时随带该来源已保存的外部显示格式（供设置弹窗即时回填/清空输入框）。
        self.assertEqual(options[0]['values']['activity_custom_text'], '爬塔{time}')
        self.assertEqual(options[1]['values']['activity_custom_text'], '爬塔{time}')
        self.assertEqual(options[2]['values']['activity_custom_text'], '正在优雅地听{name}')
        self.assertEqual(options[3]['values']['activity_custom_text'], '')

    def test_snapshot_strips_exe_and_outer_template_replaces_once(self) -> None:
        module = _load_activity_api()
        app = {
            **self._app(),
            'name': 'Demo {time}',
            'exe': r'D:\Demo\demo.exe',
        }
        api = self._api(
            module,
            apps=[app],
            source=_DEMO_APP_ID,
            formats={_DEMO_APP_ID: '{name} / {time}'},
        )
        res = api.get_self_activity()
        self.assertEqual(res['activity']['outer'], 'Demo {time} / 2 分 5 秒')
        self.assertNotIn('exe', res['activity'])


if __name__ == '__main__':
    unittest.main()
