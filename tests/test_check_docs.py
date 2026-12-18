"""`tools/check_docs.py`（文档引用门禁）的判定逻辑。

为什么需要用例
--------------
这条门禁有两侧风险，都必须钉住：

1. **漏报**：引用真的腐烂了却不报 —— 它读的是 Markdown，没有任何东西会替代它跑；
2. **误报**：报出大量"其实没问题"的引用。第一次接上本仓库时报了 418 条，其中
   415 条来自插件界面契约文档（CSS 类名、DOM 属性、运行时数据文件），没有一条是
   真腐烂。一条会误报的门禁活不过一周 —— 会被绕过、被注释掉、被删掉。

因此用例既构造"必须报"的反例（名字/路径/链接/围栏命令），也构造"必须不报"的
正例（生成物路径、产物后缀、占位符、另一份 .md 里的同名文字、插件界面文档里的
类名）。用例全部在临时仓库里构造，不碰真实文件。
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

from tools.check_docs import _code_files, _is_generated, check_docs, iter_docs, main, scan


class CheckDocsGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def _errors(self) -> list:
        return check_docs(self.root)

    def _native_scopes(self) -> None:
        """native/AGENTS.md 的 EXTRA_SCOPE 指向四个目录：临时仓库里都要在，否则先报作用域不存在。"""
        for scope in ('shell/backend', 'tools', 'docs/Releases', 'tests'):
            (self.root / scope).mkdir(parents=True, exist_ok=True)

    # ---------- 仓库现状必须过 ----------

    def test_real_repo_docs_pass(self):
        """仓库自己的 AGENTS.md 必须过门禁（防止门禁与现状漂移）。"""
        self.assertEqual(check_docs(PROJECT_ROOT), [])

    def test_scan_counts_docs_and_refs(self):
        self._write('AGENTS.md', '# 根\n\n`thing.py` 是入口。\n')
        self._write('thing.py', 'x = 1\n')

        result = scan(self.root)

        self.assertEqual(result.docs, 1)
        self.assertGreater(result.refs, 0)
        self.assertEqual(result.errors, [])

    # ---------- 名字 ----------

    def test_missing_name_is_reported(self):
        self._write('mod/AGENTS.md', '# mod\n\n关键符号 `real_name` 与 `ghost_name`。\n')
        self._write('mod/code.py', 'def real_name():\n    pass\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('mod/AGENTS.md', errors[0])
        self.assertIn('ghost_name', errors[0])

    def test_name_only_in_another_markdown_does_not_count(self):
        """另一份 .md 里的同名文字不能替被删掉的符号背书（所以只搜代码文件）。"""
        self._write('AGENTS.md', '# 根\n\n关键符号 `ghost_name`。\n')
        self._write('docs/notes.md', '这里提到过 ghost_name 这个词。\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('ghost_name', errors[0])

    def test_dotted_module_path_resolves(self):
        self._write('AGENTS.md', '# 根\n\n`tests.test_alpha` 是入口用例。\n')
        self._write('tests/test_alpha.py', 'import unittest\n')

        self.assertEqual(self._errors(), [])

    def test_placeholder_and_artifact_names_are_not_reported(self):
        self._write('AGENTS.md', '# 根\n\n版本号写成 `x.y.z`；产物是 `Cubby.zip`。\n')

        self.assertEqual(self._errors(), [])

    def test_iss_file_counts_as_code_for_names(self):
        """`.iss` 是安装器脚本（Inno Pascal），里面的指令名与函数名一样可为文档背书。"""
        self._write('AGENTS.md', '# 根\n\n安装器用 `InfoBeforeFile` 引用安装前说明页。\n')
        self._write('docs/Releases/cubby.iss', 'InfoBeforeFile=installer-notes.txt\n')

        self.assertEqual(self._errors(), [])

    def test_isl_path_must_exist(self):
        """`.isl` 是仓库里的文件：按路径引用它时同样要求真实存在。"""
        self._write('AGENTS.md', '# 根\n\n中文文案在 `docs/Releases/ChineseSimplified.isl`。\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('ChineseSimplified.isl', errors[0])

    def test_exe_names_are_exempt_as_artifacts(self):
        """`.exe` 按后缀豁免：产物名只存在于构建输出里。

        代价是拼错的产物名也查不出来 —— 这条用例把这个已知缺口钉住，改动判据时
        必须是有意为之并同步这里。
        """
        self._write('AGENTS.md', '# 根\n\n安装包是 `Cubby-Setup-1.4.0.exe` 与 `Cubby-Setupe.exe`。\n')

        self.assertEqual(self._errors(), [])

    def test_external_name_is_allowed(self):
        self._write('AGENTS.md', '# 根\n\n由 `git_commit` 在写库前校验。\n')

        self.assertEqual(self._errors(), [])

    # ---------- 路径 ----------

    def test_missing_path_is_reported(self):
        self._write('mod/AGENTS.md', '# mod\n\n见 `mod/gone.py`。\n')
        self._write('mod/here.py', 'x = 1\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('mod/gone.py', errors[0])

    def test_path_resolves_from_doc_dir_and_repo_root(self):
        self._write('mod/AGENTS.md', '# mod\n\n`here.py` 与 `res/icons/icons.svg`。\n')
        self._write('mod/here.py', 'x = 1\n')
        self._write('res/icons/icons.svg', '<svg/>\n')

        self.assertEqual(self._errors(), [])

    def test_bare_filename_resolves_anywhere_in_repo(self):
        self._write('AGENTS.md', '# 根\n\n每个插件都有 `manifest.json`。\n')
        self._write('plugins/alpha/manifest.json', '{}\n')

        self.assertEqual(self._errors(), [])

    def test_generated_paths_are_not_reported(self):
        """`dist/` 在 .gitignore 里，文档引用它是说明产物落在哪。"""
        self._write('AGENTS.md', '# 根\n\n首页由 `dist/index.html` 提供。\n')

        self.assertEqual(self._errors(), [])

    def test_frontend_build_output_is_generated_at_any_depth(self):
        """`shell/frontend/dist/index.html`：前端产物只有构建过才在，lint / docs job 不构建。

        真实事故：这条引用让 develop 的 CI 连续三次报错 —— 本机因为构建过而通过，
        CI 的 lint 与 docs 两个 job 没有 `dist/`，于是「文档引用一致性」必红。
        """
        self._write('AGENTS.md', '# 根\n\n壳首页由 `shell/frontend/dist/index.html` 提供。\n')

        self.assertEqual(self._errors(), [])

    def test_release_output_tree_is_generated(self):
        """`Cubby/`：PyInstaller 的输出树，产物表按 docs/Releases 内的相对路径写它。"""
        self._write('docs/Releases/AGENTS.md', '# Releases\n\n打包产物是 `Cubby/`。\n')

        self.assertEqual(self._errors(), [])

    def test_local_requirements_snapshot_is_generated(self):
        """`requirements.lock.txt`：`pip freeze` 写到仓库根的本地快照，干净检出里没有。"""
        self._write('docs/Releases/AGENTS.md', '# Releases\n\n本地快照是 `requirements.lock.txt`。\n')

        self.assertEqual(self._errors(), [])

    def test_real_repo_artifact_references_stay_generated(self):
        """仓库文档里指向构建产物的引用必须继续落在"生成物"分支。

        否则同一条门禁在本机（构建过）通过、在 CI（没构建）红色 —— 它的价值反过来变成噪声。
        """
        for token in ('shell/frontend/dist/index.html', 'Cubby/',
                      'native/target/release/cubby-kernel', 'native/bin/linux-x86_64/cubby-kernel',
                      'requirements.lock.txt'):
            with self.subTest(token=token):
                self.assertTrue(_is_generated(token), token)

    def test_runtime_url_is_not_a_repo_path(self):
        """前导斜杠是运行时 URL（`/shell/base.js`），不是仓库路径。"""
        self._write('AGENTS.md', '# 根\n\n插件页面引用 `/shell/base.js`。\n')

        self.assertEqual(self._errors(), [])

    def test_slug_must_exist_as_directory(self):
        self._write('AGENTS.md', '# 根\n\n脚手架模板 `hello-world` 与 `ghost-plugin`。\n')
        self._write('tools/examples/hello-world/manifest.json', '{}\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('ghost-plugin', errors[0])

    # ---------- 围栏代码块 ----------

    def test_fenced_path_is_checked(self):
        self._write('AGENTS.md', '# 根\n\n```bash\npython tools/gone.py\n```\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('围栏命令里的路径', errors[0])
        self.assertIn('tools/gone.py', errors[0])

    def test_existing_fenced_path_passes(self):
        self._write('AGENTS.md', '# 根\n\n```bash\npython tools/real.py --check\n```\n')
        self._write('tools/real.py', 'x = 1\n')

        self.assertEqual(self._errors(), [])

    def test_fenced_names_are_not_checked(self):
        """围栏块是照抄去执行的命令：参数与占位符不做名字判定。"""
        self._write('AGENTS.md', '# 根\n\n```bash\npython -m unittest tests.not_a_symbol\n```\n')

        self.assertEqual(self._errors(), [])

    # ---------- Markdown 链接 ----------

    def test_missing_markdown_link_is_reported(self):
        self._write('AGENTS.md', '# 根\n\n见 [模块文档](mod/AGENTS.md)。\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('Markdown 链接', errors[0])

    def test_existing_link_and_external_link_pass(self):
        self._write('AGENTS.md', '# 根\n\n见 [模块文档](mod/AGENTS.md) 与 [在线](https://example.com/a)。\n')
        self._write('mod/AGENTS.md', '# mod\n')

        self.assertEqual(self._errors(), [])

    # ---------- 插件界面文档 ----------

    def test_plugin_interface_doc_skips_names_but_checks_links(self):
        self._write('plugins/alpha/AGENTS.md',
                    '# alpha\n\n界面类名 `nr-card`，脚本 `js/app.js`。\n\n见 [缺失](missing.md)。\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('Markdown 链接', errors[0])

    def test_same_tokens_in_module_doc_are_reported(self):
        """边界固化：同一批 token 出现在模块文档里就必须报（判据按文档类型分开）。"""
        self._write('mod/AGENTS.md', '# mod\n\n界面类名 `nr-card`，脚本 `js/app.js`。\n')

        errors = self._errors()

        self.assertEqual(len(errors), 2, errors)

    # ---------- 原生内核（native/） ----------

    def test_native_target_is_not_scanned_or_used_as_scope(self):
        """native/target 是 cargo 构建输出：既不进 iter_docs，也不为名字引用背书。

        只断言 iter_docs 会漏掉泄漏：真正给 native/AGENTS.md 找名字的是作用域扫描
        （_code_files），它会从 native/ 递归进 target。两层都在临时根上钉住。
        """
        self._native_scopes()
        self._write('native/AGENTS.md', '# native\n\n符号 `real_symbol` 与 `leaked_symbol`。\n')
        self._write('native/core/src/lib.rs', 'pub fn real_symbol() {}\n')
        self._write('native/target/x/y.rs', 'pub fn leaked_symbol() {}\n')
        self._write('native/target/AGENTS.md', '# 构建产物里的文档\n\n`ghost_name`\n')

        docs = iter_docs(self.root)

        self.assertNotIn(self.root / 'native' / 'target' / 'AGENTS.md', docs)
        self.assertIn(self.root / 'native' / 'AGENTS.md', docs)
        self.assertEqual(_code_files(self.root / 'native', self.root),
                         [self.root / 'native' / 'core' / 'src' / 'lib.rs'])

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('leaked_symbol', errors[0])

    def test_skip_paths_only_match_relative_prefix(self):
        """SKIP_PATHS 只按相对扫描根的路径前缀剪：别处的 target/ 目录照常扫描。"""
        self._native_scopes()
        self._write('native/AGENTS.md', '# native\n\n符号 `kept_symbol`。\n')
        self._write('native/core/target/kept.rs', 'pub fn kept_symbol() {}\n')

        self.assertEqual(self._errors(), [])

    def test_rust_symbol_in_code_file_backs_reference(self):
        """`.rs` 在 CODE_SUFFIXES 里：Rust 源码里的函数名能被 native/AGENTS.md 引用。"""
        self._native_scopes()
        self._write('native/AGENTS.md', '# native\n\n入口符号 `real_symbol`。\n')
        self._write('native/core/src/lib.rs', 'pub fn real_symbol() {}\n')

        self.assertEqual(self._errors(), [])

    def test_native_generated_paths_are_not_reported(self):
        """native/target/ 与 native/bin/ 都是构建产物：干净检出里不存在，引用它们不报错。"""
        self._native_scopes()
        self._write('native/AGENTS.md',
                    '# native\n\n产物落在 `native/target/release/` 与 `native/bin/windows-x86_64/`。\n')

        self.assertEqual(self._errors(), [])

    def test_native_doc_scope_reaches_shell_backend_tools_releases_and_tests(self):
        """EXTRA_SCOPE 让 native/AGENTS.md 引用四个作用域（tests/harness 含在 tests）里的名字。"""
        self._write('native/AGENTS.md',
                    '# native\n\n平台键取自 `platform_key`，构建入口是 `build_native`，'
                    '发布收集是 `collect_data_files`，测试夹具是 `fake_kernel`。\n')
        self._write('shell/backend/native_platform.py', 'def platform_key():\n    return "windows-x86_64"\n')
        self._write('tools/build_native.py', 'def build_native():\n    return 0\n')
        self._write('docs/Releases/spec_common.py', 'def collect_data_files():\n    return []\n')
        self._write('tests/harness/fake_kernel.py', 'class fake_kernel:\n    pass\n')

        self.assertEqual(self._errors(), [])

    def test_bare_hyphenated_binary_name_is_checked_as_directory(self):
        """短横线名在散文里按目录名检查：干净检出里没有同名目录，就报缺失。"""
        self._native_scopes()
        self._write('native/AGENTS.md', '# native\n\n可执行文件是 `cubby-kernel`。\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('cubby-kernel', errors[0])

    def test_hyphenated_binary_name_passes_in_fenced_or_path_form(self):
        """包名 / 二进制名只写在围栏命令或路径形态里（如 native/bin/<platform-key>/cubby-kernel）。"""
        self._native_scopes()
        self._write('native/AGENTS.md',
                    '# native\n\n```bash\ncargo run --bin cubby-kernel -- --version\n```\n\n'
                    '产物是 `native/bin/<platform-key>/cubby-kernel`。\n')

        self.assertEqual(self._errors(), [])

    def test_missing_rust_symbol_and_path_are_reported(self):
        """不存在的 Rust 符号与 .rs 路径仍然要报 —— 适配不能把判据整体放松。"""
        self._native_scopes()
        self._write('native/AGENTS.md',
                    '# native\n\n符号 `ghost_rust_symbol`、路径 `native/core/src/gone.rs`。\n')
        self._write('native/core/src/lib.rs', 'pub fn real_symbol() {}\n')

        errors = self._errors()

        self.assertEqual(len(errors), 2, errors)
        self.assertTrue(any('ghost_rust_symbol' in error for error in errors), errors)
        self.assertTrue(any('native/core/src/gone.rs' in error for error in errors), errors)

    def test_cargo_lockfile_is_checked_as_path(self):
        """`Cargo.lock` 按路径检查文件在不在，而不是当符号名去代码里搜。"""
        self._native_scopes()
        self._write('native/AGENTS.md', '# native\n\n锁定文件 `Cargo.lock` 入库。\n')
        self._write('native/Cargo.lock', '# lockfile\n')

        self.assertEqual(self._errors(), [])

    def test_main_with_root_flag_scans_temp_repo(self):
        """`--root` 指定的根就是 SKIP_PATHS 的基准：临时仓库里 native/target 同样不被扫。"""
        self._native_scopes()
        self._write('native/AGENTS.md', '# native\n\n`real_symbol`。\n')
        self._write('native/core/src/lib.rs', 'pub fn real_symbol() {}\n')
        self._write('native/target/x/y.rs', 'pub fn leaked_symbol() {}\n')

        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(['--root', str(self.root)])
        self.assertEqual(code, 0, out.getvalue())

        self._write('native/AGENTS.md', '# native\n\n`leaked_symbol`。\n')
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = main(['--root', str(self.root)])
        self.assertEqual(code, 1)
        self.assertIn('leaked_symbol', err.getvalue())

    # ---------- 作用域本身 ----------

    def test_declared_extra_scope_must_exist(self):
        self._write('shell/backend/AGENTS.md', '# backend\n')

        errors = self._errors()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn('docs/Releases', errors[0])

    def test_skipped_dirs_are_not_scanned(self):
        """venv / node_modules / .build 里的同名文档不参与（那是依赖与产物）。"""
        self._write('venv/lib/AGENTS.md', '# 依赖里的文档\n\n`ghost_name`\n')

        result = scan(self.root)

        self.assertEqual(result.docs, 0)
        self.assertEqual(result.errors, [])

    def test_release_build_tree_is_not_scanned(self):
        """发布构建的输出树（docs/Releases/Cubby/）带插件文档副本，不参与门禁。

        真实事故：本机构建过一次 release 后，这个目录里的 plugins/*/AGENTS.md 被
        当作仓库文档扫描，报出 488 条引用缺失；同一棵树在 CI 上不存在，于是门禁在
        本机与 CI 上给出相反结论。
        """
        self._write('docs/Releases/Cubby/plugins/AGENTS.md',
                    '# 打包副本\n\n`RUNTIME_FIELD_READERS`\n\n见 [根](../AGENTS.md)。\n')
        self._write('docs/Releases/Cubby/plugins/alpha/backend/main.py', 'x = 1\n')

        result = scan(self.root)

        self.assertEqual(result.docs, 0)
        self.assertEqual(result.errors, [])


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
