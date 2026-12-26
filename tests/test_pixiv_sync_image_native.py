"""pixiv-sync 的 GIF / ugoira 转换接线测试（假适配器 + 可选真实 Rust 库）。

运行时不导入 Pillow；Pillow 只在测试中生成 GIF/ugoira 夹具并解码对拍。真实 Rust 编码
用例需要已构建宿主动态库（``tools/build_native.py``），缺失时跳过，不影响假适配器接线用例。
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIXIV_BACKEND = PROJECT_ROOT / 'plugins' / 'pixiv-sync' / 'backend'
for _path in (str(PROJECT_ROOT), str(PIXIV_BACKEND), str(PIXIV_BACKEND / 'libs')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from pixiv_mini import PixivError
from pixiv_sync import gif_convert, ugoira

from shell.backend import image_native


def _native_image(data: bytes, frames: int = 2, mime: str = 'image/webp'):
    return image_native.NativeImage(
        data=data, mime=mime, width=16, height=12, frames=frames, format=5,
    )


def _riff_chunks(data: bytes) -> list[bytes]:
    chunks = []
    offset = 12
    while offset + 8 <= len(data):
        name = data[offset:offset + 4]
        size = int.from_bytes(data[offset + 4:offset + 8], 'little')
        chunks.append(name)
        offset += 8 + size + (size & 1)
    return chunks


class GifConvertWiringTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.src = self.dir / 'anim.gif'
        self.src.write_bytes(b'GIF89a-source')

    def test_success_writes_atomically_via_adapter_and_removes_tmp(self):
        dst = self.dir / 'out' / 'anim.webp'
        with mock.patch.object(image_native, 'gif_to_webp',
                               return_value=_native_image(b'RIFF-webp')) as call:
            self.assertTrue(gif_convert.convert_gif_to_webp(self.src, dst))
        call.assert_called_once_with(self.src)
        self.assertEqual(dst.read_bytes(), b'RIFF-webp')
        self.assertEqual([p.name for p in dst.parent.iterdir()], ['anim.webp'])

    def test_missing_adapter_module_is_failure_not_pillow_fallback(self):
        dst = self.dir / 'out.webp'
        self.src.write_bytes(b'GIF89a')
        before = self.src.read_bytes()
        with mock.patch.dict(sys.modules, {'shell.backend.image_native': None}):
            # import 机制对 sys.modules=None 会抛 ImportError；直接验证函数捕获并返回 False。
            self.assertFalse(gif_convert.convert_gif_to_webp(self.src, dst))
        self.assertEqual(self.src.read_bytes(), before)
        self.assertFalse(dst.exists())
        self.assertFalse(dst.with_name(dst.name + '.tmp').exists())

    def test_unavailable_unknown_and_too_large_cleanup_and_keep_existing_dst(self):
        dst = self.dir / 'out.webp'
        for error in (
            image_native.NativeImageUnavailable('no lib'),
            image_native.NativeImageError('gif_to_webp', 1),
            image_native.NativeImageError('gif_to_webp', 3),
        ):
            with self.subTest(error=error):
                dst.write_bytes(b'previous')
                with mock.patch.object(image_native, 'gif_to_webp', side_effect=error):
                    self.assertFalse(gif_convert.convert_gif_to_webp(self.src, dst))
                self.assertEqual(dst.read_bytes(), b'previous')
                self.assertFalse(dst.with_name(dst.name + '.tmp').exists())
                self.assertEqual(self.src.read_bytes(), b'GIF89a-source')

    def test_write_or_replace_failure_cleans_tmp(self):
        dst = self.dir / 'out.webp'
        with mock.patch.object(image_native, 'gif_to_webp',
                               return_value=_native_image(b'webp')), \
                mock.patch('shell.backend.atomic_write.os.replace',
                           side_effect=OSError('disk full')):
            self.assertFalse(gif_convert.convert_gif_to_webp(self.src, dst))
        self.assertFalse(dst.exists())
        self.assertEqual(list(self.dir.iterdir()), [self.src])

    def test_convert_downloaded_deletes_source_only_on_success(self):
        with mock.patch.object(image_native, 'gif_to_webp',
                               return_value=_native_image(b'webp')):
            self.assertTrue(gif_convert.convert_downloaded_gif(self.src))
        self.assertFalse(self.src.exists())
        self.assertEqual((self.dir / 'anim.webp').read_bytes(), b'webp')

        other = self.dir / 'keep.gif'
        other.write_bytes(b'GIF89a')
        with mock.patch.object(image_native, 'gif_to_webp',
                               side_effect=image_native.NativeImageError('gif_to_webp', 3)):
            self.assertFalse(gif_convert.convert_downloaded_gif(other))
        self.assertTrue(other.exists())
        self.assertFalse((self.dir / 'keep.webp').exists())


class UgoiraWiringTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.zip_path = self.dir / 'frames.zip'
        with zipfile.ZipFile(self.zip_path, 'w') as archive:
            archive.writestr('dir/b.png', b'frame-two')
            archive.writestr('a.jpg', b'frame-one')
            archive.writestr('c.bin', b'frame-three')
        self.frames = [
            {'file': 'dir/b.png', 'delay': 80},
            {'file': 'a.jpg', 'delay': 0},
            {'file': 'c.bin', 'delay': 140},
        ]

    def test_convert_writes_frames_in_order_and_calls_adapter(self):
        out = self.dir / 'out' / 'result.webp'
        seen: dict = {}
        temp_parents: list[Path] = []

        def fake_dimensions(path):
            temp_parents.append(Path(path).parent)
            return (16, 12)

        def fake_native(paths, delays, quality=90.0, loop_count=0):
            seen['paths'] = [Path(p) for p in paths]
            seen['contents'] = [Path(p).read_bytes() for p in paths]
            seen['suffixes'] = [Path(p).suffix for p in paths]
            seen['delays'] = list(delays)
            seen['quality'] = quality
            seen['loop'] = loop_count
            return _native_image(b'RIFF-webp', frames=3)

        with mock.patch.object(image_native, 'dimensions', side_effect=fake_dimensions), \
                mock.patch.object(image_native, 'ugoira_to_webp', side_effect=fake_native):
            count = ugoira.convert(self.zip_path, self.frames, out)
        self.assertEqual(count, 3)
        self.assertEqual(out.read_bytes(), b'RIFF-webp')
        self.assertEqual(seen['contents'], [b'frame-two', b'frame-one', b'frame-three'])
        self.assertEqual(seen['suffixes'], ['.png', '.jpg', '.png'])
        self.assertEqual(seen['delays'], [80, 100, 140])
        self.assertAlmostEqual(seen['quality'], 90.0)
        self.assertEqual(seen['loop'], 0)
        self.assertTrue(temp_parents)
        self.assertFalse(temp_parents[0].exists(), '系统临时目录必须清理')
        self.assertEqual([p.name for p in out.parent.iterdir()], ['result.webp'])

    def test_bad_zip_and_missing_frame_raise_pixiv_error(self):
        bad = self.dir / 'bad.zip'
        bad.write_bytes(b'not a zip')
        with self.assertRaises(PixivError):
            ugoira.convert(bad, self.frames, self.dir / 'out.webp')
        with self.assertRaises(PixivError):
            ugoira.convert(self.zip_path, [{'file': 'missing.png', 'delay': 100}],
                           self.dir / 'out.webp')
        with self.assertRaises(PixivError):
            ugoira.convert(self.zip_path, [], self.dir / 'out.webp')

    def test_frame_count_and_file_size_limits(self):
        with mock.patch.object(ugoira, 'MAX_FRAMES', 1):
            with self.assertRaises(PixivError) as caught:
                ugoira.convert(self.zip_path, self.frames, self.dir / 'out.webp')
            self.assertIn('超过上限', str(caught.exception))
        with mock.patch.object(ugoira, 'MAX_FILE_BYTES', 3):
            with self.assertRaises(PixivError) as caught:
                ugoira.convert(self.zip_path, self.frames, self.dir / 'out.webp')
            self.assertIn('体积', str(caught.exception))

    def test_cumulative_pixels_limit_checks_headers_before_encoding(self):
        out = self.dir / 'out.webp'
        with mock.patch.object(image_native, 'dimensions', return_value=(4, 4)), \
                mock.patch.object(ugoira, 'MAX_TOTAL_PIXELS', 20), \
                mock.patch.object(image_native, 'ugoira_to_webp',
                                  side_effect=AssertionError('超限前不得进入编码')), \
                self.assertRaises(PixivError) as caught:
            ugoira.convert(self.zip_path, self.frames, out)
        self.assertIn('累计像素超上限', str(caught.exception))
        self.assertFalse(out.exists())

    def test_native_failures_raise_with_code_and_cleanup(self):
        out = self.dir / 'out.webp'
        out.write_bytes(b'old-target')
        temp_parents: list[Path] = []

        def dimensions(path):
            temp_parents.append(Path(path).parent)
            return (16, 12)

        for error, expected in (
            (image_native.NativeImageUnavailable('no lib'), 'Rust 图像库不可用'),
            (image_native.NativeImageError('ugoira_to_webp', 3), 'too_large (3)'),
            (image_native.NativeImageError('ugoira_to_webp', 2), 'invalid_image (2)'),
        ):
            with self.subTest(error=error), \
                    mock.patch.object(image_native, 'dimensions', side_effect=dimensions), \
                    mock.patch.object(image_native, 'ugoira_to_webp', side_effect=error):
                with self.assertRaises(PixivError) as caught:
                    ugoira.convert(self.zip_path, self.frames, out)
                self.assertIn(expected, str(caught.exception))
                self.assertEqual(out.read_bytes(), b'old-target')
                self.assertFalse(out.with_name(out.name + '.tmp').exists())
        self.assertTrue(temp_parents)
        for parent in temp_parents:
            self.assertFalse(parent.exists(), '失败路径也必须清理系统临时目录')

        # 空输出数据按失败处理：不得用空内容替换旧目标
        with mock.patch.object(image_native, 'dimensions', return_value=(16, 12)), \
                mock.patch.object(image_native, 'ugoira_to_webp',
                                  return_value=_native_image(b'', frames=0)), \
                self.assertRaises(PixivError):
            ugoira.convert(self.zip_path, self.frames, out)
        self.assertEqual(out.read_bytes(), b'old-target')

    def test_output_replace_failure_cleans_temp_and_keeps_existing_target(self):
        out = self.dir / 'out.webp'
        out.write_bytes(b'old-target')
        with mock.patch.object(image_native, 'dimensions', return_value=(16, 12)), \
                mock.patch.object(image_native, 'ugoira_to_webp',
                                  return_value=_native_image(b'new-webp')), \
                mock.patch('shell.backend.atomic_write.os.replace',
                           side_effect=OSError('disk full')), \
                self.assertRaises(PixivError) as caught:
            ugoira.convert(self.zip_path, self.frames, out)
        self.assertIn('动画 WebP 编码失败', str(caught.exception))
        self.assertEqual(out.read_bytes(), b'old-target')
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()),
                         ['frames.zip', 'out.webp'])


@unittest.skipUnless(image_native.available(),
                     '宿主 cubby_image 动态库不可用（开发态先运行 tools/build_native.py）')
class RealNativeGifUgoiraTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _frames_rgba(self):
        from PIL import Image

        frames = []
        for color in ((220, 20, 20, 255), (20, 200, 20, 255), (20, 40, 220, 255)):
            image = Image.new('RGBA', (12, 8), color)
            frames.append(image)
        return frames

    def test_gif_multi_frame_loop_durations_and_pixels(self):
        from PIL import Image

        gif = self.dir / 'anim.gif'
        webp = self.dir / 'anim.webp'
        frames = self._frames_rgba()
        frames[0].save(gif, format='GIF', save_all=True, append_images=frames[1:],
                       duration=[80, 120, 50], loop=3, disposal=2)
        self.assertTrue(gif_convert.convert_gif_to_webp(gif, webp))
        with Image.open(webp) as out:
            self.assertEqual(out.format, 'WEBP')
            self.assertEqual(getattr(out, 'n_frames', 1), 3)
            self.assertEqual(int(out.info.get('loop', -1)), 3)
            durations = []
            pixels = []
            for index in range(out.n_frames):
                out.seek(index)
                out.load()
                durations.append(int(out.info.get('duration') or 0))
                pixels.append(out.convert('RGB').getpixel((0, 0)))
            self.assertEqual(durations, [80, 120, 50])
            self.assertEqual(pixels, [(220, 20, 20), (20, 200, 20), (20, 40, 220)])
        self.assertEqual([p.name for p in self.dir.iterdir()], ['anim.gif', 'anim.webp'])

    def test_gif_single_frame_is_static_lossless_vp8l(self):
        from PIL import Image

        gif = self.dir / 'single.gif'
        webp = self.dir / 'single.webp'
        Image.new('RGB', (12, 8), (17, 34, 51)).save(gif, format='GIF')
        self.assertTrue(gif_convert.convert_gif_to_webp(gif, webp))
        data = webp.read_bytes()
        chunks = _riff_chunks(data)
        self.assertIn(b'VP8L', chunks)
        self.assertNotIn(b'ANIM', chunks)
        with Image.open(webp) as out:
            self.assertEqual(getattr(out, 'n_frames', 1), 1)
            self.assertEqual(out.convert('RGB').getpixel((0, 0)), (17, 34, 51))

    def test_convert_downloaded_gif_deletes_source_on_success(self):
        from PIL import Image

        gif = self.dir / 'download.gif'
        Image.new('RGB', (8, 8), (10, 20, 30)).save(gif, format='GIF')
        self.assertTrue(gif_convert.convert_downloaded_gif(gif))
        self.assertFalse(gif.exists())
        self.assertTrue((self.dir / 'download.webp').is_file())

    def test_large_desktop_gif_above_old_16m_output_limit_still_converts(self):
        """评审回归：4400×4000 随机调色板 GIF 旧 Pillow 可转出约 17.6MB，不应再被 16MiB 拒绝。"""
        from PIL import Image

        width, height = 4400, 4000
        image = Image.frombytes('P', (width, height), os.urandom(width * height))
        image.putpalette(list(os.urandom(768)))
        gif = self.dir / 'noise.gif'
        image.save(gif, format='GIF')
        webp = self.dir / 'noise.webp'
        limits = image_native.default_limits()
        self.assertEqual(limits['max_animation_output_bytes'], 64 * 1024 * 1024)
        self.assertTrue(gif_convert.convert_gif_to_webp(gif, webp))
        data = webp.read_bytes()
        self.assertGreater(len(data), 16 * 1024 * 1024)
        self.assertLessEqual(len(data), 64 * 1024 * 1024)
        self.assertEqual(data[:4], b'RIFF')
        self.assertEqual(data[8:12], b'WEBP')
        self.assertEqual(list(self.dir.glob('*.tmp')), [])

    def test_ugoira_real_frames_order_durations_alpha_and_loop(self):
        from PIL import Image

        gif_zip = self.dir / 'ugoira.zip'
        out = self.dir / 'ugoira.webp'
        # alpha 0/64/128 均被丢弃为不透明，RGB 原值保留（不经透明合成）
        colors = ((240, 10, 10, 0), (10, 230, 10, 64), (10, 10, 230, 128))
        frames = [Image.new('RGBA', (16, 12), color) for color in colors]
        with zipfile.ZipFile(gif_zip, 'w') as archive:
            for index, frame in enumerate(frames):
                buffer = io.BytesIO()
                frame.save(buffer, format='PNG')
                archive.writestr(f'000{index}.png', buffer.getvalue())
        metadata = [
            {'file': '0000.png', 'delay': 100},
            {'file': '0001.png', 'delay': 120},
            {'file': '0002.png', 'delay': 140},
        ]
        self.assertEqual(ugoira.convert(gif_zip, metadata, out), 3)
        self.assertEqual(list(out.parent.glob('*.tmp')), [])
        with Image.open(out) as result:
            self.assertEqual(result.format, 'WEBP')
            self.assertEqual(getattr(result, 'n_frames', 1), 3)
            durations = []
            rgbs = []
            alphas = []
            for index in range(result.n_frames):
                result.seek(index)
                result.load()
                durations.append(int(result.info.get('duration') or 0))
                rgba = result.convert('RGBA')
                pixel = rgba.getpixel((0, 0))
                rgbs.append(pixel[:3])
                alphas.append(pixel[3])
            self.assertEqual(durations, [100, 120, 140])
            self.assertEqual(alphas, [255, 255, 255])
            expected_colors = [(240, 10, 10), (10, 230, 10), (10, 10, 230)]
            for got, expected in zip(rgbs, expected_colors, strict=True):
                for channel_got, channel_expected in zip(got, expected, strict=True):
                    self.assertLessEqual(abs(channel_got - channel_expected), 24)


if __name__ == '__main__':
    unittest.main()
