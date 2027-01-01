"""`tools/build_licenses.py` 的去重、确定性、`--check` 与无损保留断言。

为什么需要用例
--------------
发布包只分发单文件 `licenses/THIRD_PARTY_LICENSES.txt`，它是仓库原始许可目录的聚合视图：
- 规范化正文相同的许可（换行/行尾空白/末尾空行不同）只保留一份，但每个组件仍按索引能
  映射到正确的许可编号；
- 输出必须与文件系统遍历顺序无关，重复生成逐字节一致，`--check` 才能当门禁；
- 去重不能丢任何唯一许可正文（BoringSSL/OpenSSL/aws-lc、IJG、libwebp、Wintun 等条款
  都必须完整留在输出里）。

用例全部用临时仓库构造，真实仓库的无损断言直接调用内存生成，不要求预先落盘。

运行：
    python -m unittest tests.test_build_licenses -v
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools import build_licenses


class NormalizeAndDedupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write(self, rel: str, content: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))
        return path

    def test_normalize_unifies_newlines_and_trailing_whitespace(self):
        self.assertEqual(
            build_licenses.normalize_license_text('a  \r\nb\t\r\n\r\n\r\n'),
            'a\nb',
        )
        self.assertEqual(
            build_licenses.normalize_license_text('\r\nline with indent   \r\n\r\n'),
            '\nline with indent',
        )
        self.assertEqual(build_licenses.normalize_license_text(''), '')

    def test_duplicate_texts_dedup_and_index_is_sorted(self):
        self._write('licenses/python/pkg-1.0/LICENSE',
                    'MIT License\r\n\r\nCopyright (c) 2026 Demo   \r\n\r\n\r\n')
        self._write('licenses/rust/crate-0.1/LICENSE-MIT',
                    'MIT License\n\nCopyright (c) 2026 Demo\n')
        self._write('licenses/rust/crate-0.1/LICENSE-APACHE',
                    'Apache License\nVersion 2.0\n')
        self._write('licenses/wintun/LICENSE.txt', 'Wintun Prebuilt Binaries License\n')
        self._write('licenses/python/README.md', 'README should be ignored\n')
        self._write('licenses/rust/crate-0.1/vendor/README.md', 'README should be ignored\n')

        bundle = build_licenses.build_bundle(self.root)

        self.assertEqual(bundle.raw_file_count, 4)
        self.assertEqual(bundle.unique_count, 3)
        self.assertEqual(bundle.component_count, 3)
        content = bundle.content
        self.assertNotIn('README should be ignored', content)
        self.assertNotIn('\r', content)
        self.assertTrue(content.endswith('\n'))
        self.assertIn('## 索引 / Component Index', content)
        self.assertIn('## 许可原文 / License Texts', content)
        self.assertIn('licenses/python/pkg-1.0/LICENSE', content)
        self.assertIn('共用组件数：2', content)

        index_lines = [
            line for line in content.splitlines()
            if line.startswith(('python/', 'rust/', 'wintun:'))
        ]
        self.assertEqual(
            index_lines,
            [
                'python/pkg-1.0: [L001] LICENSE',
                'rust/crate-0.1: [L002] LICENSE-APACHE, [L001] LICENSE-MIT',
                'wintun: [L003] LICENSE.txt',
            ],
        )
        # 许可原文按代表路径顺序输出：L001/L002/L003 各一段。
        self.assertEqual(content.count('代表路径：'), 3)
        self.assertLess(content.index('### [L001]'), content.index('### [L002]'))
        self.assertLess(content.index('### [L002]'), content.index('### [L003]'))

    def test_rendering_is_deterministic_regardless_of_creation_order(self):
        files = {
            'licenses/rust/b-1.0/LICENSE-MIT': 'MIT\n',
            'licenses/rust/b-1.0/LICENSE-APACHE': 'Apache\n',
            'licenses/python/a-1.0/LICENSE': 'MIT\n',
            'licenses/wintun/LICENSE.txt': 'Wintun\n',
        }
        for rel, text in files.items():
            self._write(rel, text)
        first = build_licenses.build_bundle(self.root).content
        second = build_licenses.build_bundle(self.root).content
        self.assertEqual(first, second)

        with tempfile.TemporaryDirectory() as other_td:
            other = Path(other_td)
            for rel, text in reversed(list(files.items())):
                path = other / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode('utf-8'))
            self.assertEqual(build_licenses.build_bundle(other).content, first)


class CheckModeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._write('licenses/python/demo-1.0/LICENSE', 'Demo License\n\nText\n')
        self._write('licenses/rust/demo-0.1/LICENSE-MIT', 'Demo License\n\nText\n')
        self.output = self.root / 'licenses' / 'THIRD_PARTY_LICENSES.txt'

    def _write(self, rel: str, content: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))
        return path

    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = build_licenses.main(argv, root=self.root)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_generate_then_check_passes_with_summary(self):
        code, out, err = self._run([])
        self.assertEqual(code, 0, out + err)
        self.assertTrue(self.output.is_file())
        self.assertIn('已生成 licenses/THIRD_PARTY_LICENSES.txt', out)
        expected_bytes = self.output.read_bytes()
        self.assertNotIn(b'\r', expected_bytes)

        code, out, err = self._run(['--check'])
        self.assertEqual(code, 0, out + err)
        self.assertIn('licenses: OK', out)
        self.assertIn('2 个组件', out)
        self.assertIn('2 份原始文件', out)
        self.assertIn('1 份唯一许可正文', out)
        self.assertIn(f'{len(expected_bytes)} 字节', out)

    def test_check_missing_output_returns_nonzero(self):
        self.assertFalse(self.output.exists())
        code, _, err = self._run(['--check'])
        self.assertNotEqual(code, 0)
        self.assertIn('缺少', err)
        self.assertIn('licenses/THIRD_PARTY_LICENSES.txt', err)

    def test_check_detects_output_drift(self):
        code, _, _ = self._run([])
        self.assertEqual(code, 0)
        self.output.write_bytes(self.output.read_bytes() + b'extra\n')

        code, _, err = self._run(['--check'])
        self.assertNotEqual(code, 0)
        self.assertIn('不一致', err)
        self.assertIn('重新生成', err)

    def test_check_detects_source_drift(self):
        code, _, _ = self._run([])
        self.assertEqual(code, 0)
        self._write('licenses/python/demo-1.0/LICENSE', 'Changed License\n')

        code, _, err = self._run(['--check'])
        self.assertNotEqual(code, 0)
        self.assertIn('不一致', err)

    def test_check_fails_when_no_sources_exist(self):
        with tempfile.TemporaryDirectory() as empty_td:
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = build_licenses.main(['--check'], root=Path(empty_td))
        self.assertNotEqual(code, 0)
        self.assertIn('没有找到', stderr.getvalue())


class RealRepositoryLosslessTests(unittest.TestCase):
    def test_real_licenses_render_preserves_every_unique_text(self):
        bundle = build_licenses.build_bundle(PROJECT_ROOT)
        sources = build_licenses.collect_sources(PROJECT_ROOT)
        unique_texts = {source.normalized for source in sources}

        self.assertEqual(bundle.raw_file_count, len(sources))
        self.assertEqual(bundle.unique_count, len(unique_texts))
        self.assertLess(bundle.unique_count, bundle.raw_file_count,
                        '真实许可目录里应有重复正文可去重')
        self.assertIn('第三方许可聚合文件', bundle.content)
        self.assertIn('tools/build_licenses.py', bundle.content)
        for text in unique_texts:
            self.assertIn(text, bundle.content, '唯一许可正文必须完整保留')

    def test_protected_clauses_are_fully_retained(self):
        content = build_licenses.build_bundle(PROJECT_ROOT).content
        protected_paths = [
            'licenses/rust/aws-lc-sys-0.48.0/aws-lc/LICENSE',
            'licenses/rust/aws-lc-sys-0.48.0/aws-lc/third_party/fiat/LICENSE',
            'licenses/rust/ring-0.17.14/LICENSE-BoringSSL',
            'licenses/rust/ring-0.17.14/LICENSE-other-bits',
            'licenses/rust/jpeg-encoder-0.7.1/LICENSE-IJG',
            'licenses/rust/libwebp-sys2-0.2.0/c_src/COPYING',
            'licenses/rust/libwebp-sys2-0.2.0/c_src/PATENTS',
            'licenses/rust/r-efi-7.2.0/AUTHORS',
            'licenses/rust/cfg_aliases-0.2.2/NOTICES.md',
            'licenses/python/pycryptodome-4.8.0/src/mldsa-native/LICENSE',
            'licenses/python/pycryptodome-4.8.0/src/mlkem-native/LICENSE',
            'licenses/wintun/LICENSE.txt',
        ]
        for rel in protected_paths:
            with self.subTest(rel=rel):
                raw = (PROJECT_ROOT / rel).read_bytes().decode('utf-8-sig')
                normalized = build_licenses.normalize_license_text(raw)
                self.assertIn(normalized, content)

    def test_committed_bundle_matches_generated_content(self):
        expected = build_licenses.build_bundle(PROJECT_ROOT).content.encode('utf-8')
        actual = (PROJECT_ROOT / 'licenses' / 'THIRD_PARTY_LICENSES.txt').read_bytes()
        self.assertEqual(
            actual,
            expected,
            '已提交的 licenses/THIRD_PARTY_LICENSES.txt 过期，请运行 tools/build_licenses.py',
        )

    def test_real_index_maps_components_to_license_ids(self):
        content = build_licenses.build_bundle(PROJECT_ROOT).content
        self.assertIn('python/aiohttp-3.14.5:', content)
        self.assertIn('rust/ahash-0.8.17:', content)
        self.assertIn('rust/ahash-0.8.17: [L', content)
        self.assertIn('LICENSE-APACHE', content)
        self.assertIn('LICENSE-MIT', content)
        self.assertIn('wintun: [L', content)
        self.assertIn('LICENSE.txt', content)


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
