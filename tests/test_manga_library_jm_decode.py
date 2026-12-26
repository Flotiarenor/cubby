"""禁漫图片乱序重排的用例（纯计算 + 适配层接线 + 可选真实 Rust 库，不联网）。

这些断言钉住的是**协议常量与条带数学**：分割阈值、摘要取档、余数补在第一条上。
运行时只调用 ``shell.backend.image_native.reorder_strips``（Rust C ABI），不再有 Pillow
对象 API 的 ``decode`` 或 Pillow 回退；Pillow 仅在测试里生成夹具/解码对拍。
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend import image_native
from shell.backend.plugin_utils import load_sibling

PLUGIN_BACKEND = PROJECT_ROOT / 'plugins' / 'manga-library' / 'backend'
#: 禁漫客户端是 `backend/libs` 下的 vendored 模块（与 pixiv-sync 的 pixiv_mini 同形态），
#: 不是插件后端组件；按文件路径加载，避免依赖测试进程的 sys.path 状态。
jm = load_sibling(str(PLUGIN_BACKEND / 'libs' / 'jm_mini.py'), 'jm_mini',
                  'manga_library_jm')
decode = jm


def _tiny_image(rows: int, width: int = 8):
    """生成一张每行颜色不同的竖条测试图（按行号着色，便于判断重排是否生效）。"""
    from PIL import Image

    image = Image.new('RGB', (width, rows))
    for y in range(rows):
        image.paste((y % 256, 0, 0), (0, y, width, y + 1))
    return image


def _scramble(image, num: int):
    """按站点的方式把条带打乱：站点重排的逆操作。"""
    from PIL import Image

    width, height = image.size
    out = Image.new('RGB', (width, height))
    over = height % num
    for index in range(num):
        move = height // num
        y_src = height - move * (index + 1) - over
        y_dst = move * index
        if index == 0:
            move += over
        else:
            y_dst += over
        out.paste(image.crop((0, y_dst, width, y_dst + move)), (0, y_src, width, y_src + move))
    return out


def _real_native_available() -> bool:
    return image_native.available()


class SegmentationNumTests(unittest.TestCase):

    def test_below_scramble_threshold_is_untouched(self):
        self.assertEqual(decode.segmentation_num(220980, 220979, '00001'), 0)

    def test_fixed_ten_strips_between_thresholds(self):
        self.assertEqual(decode.segmentation_num(220980, 220980, '00001'), 10)
        self.assertEqual(decode.segmentation_num(220980, 268849, '00001'), 10)

    def test_hashed_buckets_after_threshold(self):
        # 与 jmcomic 实测一致：章节 1043134、图片 00001 → 4 条
        self.assertEqual(decode.segmentation_num(220980, 1043134, '00001'), 4)

    def test_bucket_count_drops_to_eight_after_421926(self):
        """421926 之后摘要只取 8 档，取模基数变了，条数必须跟着变。"""
        import hashlib

        aid = 421926
        digest = hashlib.md5(f'{aid}00001'.encode()).hexdigest()
        expected = ord(digest[-1]) % 8 * 2 + 2
        self.assertEqual(decode.segmentation_num(220980, aid, '00001'), expected)
        before = decode.segmentation_num(220980, aid - 1, '00001')
        digest_before = hashlib.md5(f'{aid - 1}00001'.encode()).hexdigest()
        self.assertEqual(before, ord(digest_before[-1]) % 10 * 2 + 2)

    def test_result_is_deterministic_and_name_sensitive(self):
        first = decode.segmentation_num(220980, 1043134, '00001')
        again = decode.segmentation_num(220980, 1043134, '00001')
        other = decode.segmentation_num(220980, 1043134, '00002')
        self.assertEqual(first, again, '同一个输入必须算出同一个分割数')
        self.assertNotEqual(first, other, '图片名参与摘要，不同图应能得到不同条数')

    def test_segmentation_is_even_and_bounded(self):
        for aid in (268850, 300000, 421925, 421926, 900000, 1043134):
            num = decode.segmentation_num(220980, aid, '00003')
            self.assertGreaterEqual(num, 2)
            self.assertLessEqual(num, 20)
            self.assertEqual(num % 2, 0, '条数必须是偶数（成对上下拼回）')


class SaveImageWiringTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_pillow_object_api_and_dependency_are_removed(self):
        self.assertFalse(hasattr(jm, 'decode'))
        self.assertFalse(hasattr(jm, '_scramble'))
        self.assertTrue(callable(jm.segmentation_num))
        self.assertTrue(callable(jm.save_image))

    def test_reorder_writes_jpeg_bytes_atomically_and_cleans_tmp(self):
        target = self.dir / 'book' / '00001.jpg'
        result = image_native.NativeImage(
            data=b'\xff\xd8fake-jpeg', mime='image/jpeg', width=4, height=120,
            frames=1, format=1,
        )
        with mock.patch.object(image_native, 'reorder_strips', return_value=result) as call:
            jm.save_image(b'raw-input', target, scramble_id=220980,
                          photo_id=1043134, source_name='00001.webp')
        call.assert_called_once_with(b'raw-input', 4, quality=75)
        self.assertEqual(target.read_bytes(), b'\xff\xd8fake-jpeg')
        self.assertEqual([p.name for p in target.parent.iterdir()], ['00001.jpg'])

    def test_gif_is_written_verbatim_without_calling_native(self):
        target = self.dir / 'anim.jpg'
        raw = b'GIF89a-animated-bytes'
        with mock.patch.object(image_native, 'reorder_strips',
                               side_effect=AssertionError('GIF 不应重排')) as call:
            jm.save_image(raw, target, scramble_id=220980, photo_id=1, source_name='00001.GIF')
        call.assert_not_called()
        self.assertEqual(target.read_bytes(), raw)

    def test_native_failure_propagates_without_partial_or_temp_file(self):
        target = self.dir / 'out.jpg'
        error = image_native.NativeImageError('reorder_strips', 2)
        with mock.patch.object(image_native, 'reorder_strips', side_effect=error), \
                self.assertRaises(image_native.NativeImageError) as caught:
            jm.save_image(b'raw', target, scramble_id=220980, photo_id=1,
                          source_name='00001.jpg')
        self.assertEqual(caught.exception.code, 2)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.dir.iterdir()), [], '不得留下临时文件')

    def test_unavailable_native_raises_instead_of_pillow_fallback(self):
        target = self.dir / 'out.jpg'
        with mock.patch.object(image_native, 'reorder_strips',
                               side_effect=image_native.NativeImageUnavailable('no lib')), \
                self.assertRaises(image_native.NativeImageUnavailable):
            jm.save_image(b'raw', target, scramble_id=220980, photo_id=1,
                          source_name='00001.jpg')
        self.assertFalse(target.exists())
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_replace_failure_cleans_temp_file(self):
        target = self.dir / 'out.jpg'
        result = image_native.NativeImage(
            data=b'jpeg', mime='image/jpeg', width=1, height=1, frames=1, format=1,
        )
        with mock.patch.object(image_native, 'reorder_strips', return_value=result), \
                mock.patch('shell.backend.atomic_write.os.replace',
                           side_effect=OSError('disk full')), self.assertRaises(OSError):
            jm.save_image(b'raw', target, scramble_id=0, photo_id=1,
                          source_name='00001.jpg')
        self.assertEqual(list(self.dir.iterdir()), [], 'os.replace 失败时要清理临时文件')

    def test_concurrent_saves_use_unique_temps_and_atomic_targets(self):
        def convert(raw, num, quality=75):
            return image_native.NativeImage(
                data=b'jpg:' + raw, mime='image/jpeg', width=4, height=8,
                frames=1, format=1,
            )

        def save(index):
            target = self.dir / f'{index}.jpg'
            jm.save_image(str(index).encode('ascii'), target, scramble_id=0, photo_id=index,
                          source_name=f'{index}.jpg')
            return target.read_bytes()

        with mock.patch.object(image_native, 'reorder_strips', side_effect=convert), \
                ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(save, range(24)))
        self.assertEqual(results, [f'jpg:{i}'.encode('ascii') for i in range(24)])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()),
                         sorted(f'{i}.jpg' for i in range(24)))


@unittest.skipUnless(_real_native_available(), '宿主 cubby_image 动态库不可用（开发态先构建）')
class SaveImageRealNativeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _check_reordered(self, source_format: str, *, tolerance: int, lossless: bool):
        from PIL import Image

        num = 4
        original = _tiny_image(121, width=6)
        scrambled = _scramble(original, num)
        buffer = io.BytesIO()
        if source_format == 'JPEG':
            scrambled.save(buffer, format='JPEG', quality=95, subsampling=0)
        elif source_format == 'WEBP':
            scrambled.save(buffer, format='WEBP', lossless=lossless)
        elif source_format == 'GIF':
            scrambled.save(buffer, format='GIF')
        else:
            scrambled.save(buffer, format=source_format)
        target = self.dir / f'out-{source_format}.jpg'
        jm.save_image(buffer.getvalue(), target, scramble_id=220980,
                      photo_id=1043134, source_name='00001.webp')
        with Image.open(target) as saved:
            self.assertEqual(saved.format, 'JPEG')
            self.assertEqual(saved.size, original.size)
            restored = saved.convert('RGB')
        # 重排逆操作应恢复原始行序；输入编码有损时逐行颜色只允许小误差。
        expected_rows = original
        # 逐行比对平均颜色：JPEG 编码有损，但条带顺序必须与期望一致
        for y in range(expected_rows.height):
            got_row = restored.crop((0, y, restored.width, y + 1)).resize((1, 1))
            exp_row = expected_rows.crop((0, y, expected_rows.width, y + 1)).resize((1, 1))
            got_pixel = got_row.getpixel((0, 0))
            exp_pixel = exp_row.getpixel((0, 0))
            self.assertLessEqual(abs(got_pixel[0] - exp_pixel[0]), tolerance,
                                 f'{source_format} row {y}: {got_pixel} vs {exp_pixel}')
        self.assertEqual(list(self.dir.glob('*.tmp')), [])

    def test_png_input_reorders_strips_in_order(self):
        self._check_reordered('PNG', tolerance=24, lossless=True)

    def test_webp_gif_and_jpeg_inputs_reorder(self):
        self._check_reordered('WEBP', tolerance=24, lossless=True)
        self._check_reordered('GIF', tolerance=24, lossless=True)
        self._check_reordered('JPEG', tolerance=40, lossless=False)

    def test_height_smaller_than_segments_keeps_image_rows(self):
        from PIL import Image

        original = _tiny_image(3, width=5)
        buffer = io.BytesIO()
        original.save(buffer, format='PNG')
        target = self.dir / 'tiny.jpg'
        # 选一个条数大于高度的作品 id（segmentation_num 固定为 10）
        jm.save_image(buffer.getvalue(), target, scramble_id=220980,
                      photo_id=220980, source_name='00001.png')
        with Image.open(target) as saved:
            self.assertEqual(saved.size, original.size)
            decoded = saved.convert('RGB')
        for y in range(3):
            got = decoded.getpixel((0, y))
            expected = original.getpixel((0, y))
            self.assertLessEqual(abs(got[0] - expected[0]), 24)


if __name__ == '__main__':  # pragma: no cover
    unittest.main()
