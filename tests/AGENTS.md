# tests

根 [AGENTS.md](../AGENTS.md) 的全局约定仍然适用。

## 运行

```bash
venv/bin/python -m unittest discover -s tests                  # 全量（本地）
venv/bin/python -m unittest tests.test_file_server_paths -v     # 单例
venv/bin/python tools/plugin_ci.py --core                       # CI 的共享测试
venv/bin/python tools/plugin_ci.py --plugin image-viewer        # CI 的单插件测试
venv/bin/python tools/shell_e2e_smoke.py                        # 壳的真实浏览器冒烟（CI 的 shell-e2e job）
```

CI 不再直接跑全量 `discover`：`tools/plugin_ci.py` 按 `test_<插件名下划线>_*` 前缀把
插件测试拆到矩阵 job，其余测试进 `--core`；两份选择器由 `tests/test_plugin_ci.py` 与
`tests/test_gate_coverage_review.py` 断言互斥、覆盖全部测试文件，并锁定"选择器 == test_owner"
与插件前缀两两不重叠。新增插件测试按该前缀命名即可，不需要改 workflow。

## 四类文件

| 类别 | 说明 |
| --- | --- |
| `test_*.py` | `unittest` 用例，被 `discover` 收集；其中一部分是下表的 `*_e2e.py`，另一部分是 `test_*_js.py`（调用 `tests/js/*.mjs` 的包装器） |
| `*_e2e.py` | 真实浏览器端到端，需要 `requirements-e2e.txt`（selenium）与 Chrome；其中壳整体链路与分隔条两条进 CI |
| `tests/js/*.mjs` | 可独立运行的用例文件（由相关的 `test_*_js.py` 用 node 驱动，**不是一一对应**：一个包装器可以跑多个 mjs，例如 image-viewer 的契约用例遍历多份分片脚本）与共享夹具（`dom_stub.mjs` `script_load_contract.mjs` `shell_scripts.mjs` `manga_library_harness.mjs`，只被别的 `.mjs` import、自己不跑断言） |

`tests/harness/` 是共享工具：多实例用例的 `app_instance.py` `browser_binary.py` `image_viewer.py` `support.py`，以及原生内核测试替身的 `fake_kernel.py` `kernel_env.py`。它们不是被测代码，也不被收集。各类文件数以目录实际内容为准，这里不再记静态数字。

手工调试脚本**不在这个目录**：它们统一放 `tools/debug/`（见 [tools/AGENTS.md](../tools/AGENTS.md)）。
`tests/` 只留被 `unittest` 收集的用例、e2e 与 `harness/` —— 一份文件是不是测试只靠文件名判断，
把"现场观察用的小工具"放在这里，只会让"被收集但什么都不测"的坑重新长回来。

## 原生内核与测试替身

`tests/harness/fake_kernel.py` 是原生内核 v1.2 协议（8 个请求方法 + `hello` 启动事件）的测试替身，只用标准库，不依赖 Rust 产物与 `shell.backend`：`--selfcheck` 自己拉起子进程逐条跑握手、每个方法、每个错误码与全部模式。

`tests/harness/kernel_env.py` 提供 `kernel_off()` / `set_kernel_off()`，把 `CUBBY_NATIVE_KERNEL` 置为 `off`，并给出基于绝对路径的假内核启动参数（`fake_kernel_argv`）与注入工厂（`fake_kernel_process`）。直接跑 `unittest` / `discover` 不经过 `tools/plugin_ci.py` 的默认值，所以加载壳后端的测试模块要在 `setUpModule` 里自己调用 `set_kernel_off`；`plugin_ci` 的 `setdefault` 只是兜底，不覆盖已显式设置的 `CUBBY_NATIVE_KERNEL`。

S3 起协议级用例以 `KernelProcess(argv=kernel_env.fake_kernel_argv(...))` 显式注入假内核；`tests/test_native_kernel.py` 的 `setUpModule` 默认 `off`，每个用例 `addCleanup` 调 `reset_kernel_for_tests()` 并恢复环境变量。该模块覆盖握手、乱序、并发、超时先取消再终止、崩溃与重启单飞、冷却、非法 JSON、超长行、stderr 洪泛、关闭时在途失败、父进程硬退出无残留、`media_kernel` 的 `KernelOutcome` 映射、能力表懒启动与缓存、路径本地拒绝与平台键一致性。真实内核验证走 `tools/debug/kernel_session.py` 与 CI 的 kernel-e2e 作业，不用单元测试里的真实解码样本。

## 规则

- **跑测试前先构建前端**：壳首页由 `shell/frontend/dist/index.html` 提供，而 `dist/` 不在仓库里；否则 `test_file_server_shell_state.py` 的用例拿不到首页。CI 在 `unittest` 之前先执行 `npm --prefix shell/frontend run build`。
- **node 缺失时 `tests/js/*.mjs` 静默跳过**：驱动都带 `@unittest.skipUnless(shutil.which('node'), …)`，"全绿"不代表前端逻辑被测过。
- **e2e 需要单装依赖**：`venv/Scripts/pip install -r requirements-e2e.txt`（selenium）；未安装时其余 7 个 e2e 自动跳过。壳整体链路（`test_shell_browser_e2e.py`）与分隔条（`test_splitter_browser_e2e.py`）是例外：`tools/shell_e2e_smoke.py` 在 CI 的 shell-e2e job 里跑它们，入口把"用例被跳过""用例数少于预期"都判为失败，所以缺 selenium / Chrome / 前端产物会红，而不是绿着什么都没测。Selenium Manager 会把驱动解到当前工作目录，所以 `chromedriver/` 与 `se-metadata.json` 在 `.gitignore` 中。
- **新增 `test_*.py` 必须真的产出用例**：`unittest discover` 会导入文件名匹配的文件，一个没有 `TestCase` 的 `test_*.py` 会静默地什么都不测；门禁是 `python tools/check_tests.py`。
- **运行时禁止 Pillow**：`tests/test_no_pillow_runtime.py` 用 AST 检查 `main.py`、`shell/**`、`plugins/**/*.py`（含随包 tool 脚本）不导入 `PIL`，并检查 `requirements.txt`、`HIDDEN_IMPORTS` 与运行时许可清单；另起子进程屏蔽 `PIL` 导入并实际调用运行时图像/图标/哈希/转换接线。Pillow 仅可作开发/测试夹具或对拍 oracle（`requirements-dev.txt`），测试里用 `mock`/假适配器或在已构建宿主 FFI 库时做真实对拍；不得在运行时模块加 Pillow 回退。

## 门禁

```bash
venv/bin/python tools/check_tests.py
venv/bin/python -m unittest tests.test_no_print_in_runtime    # 运行时禁止 print（发行版 console=False）
```
