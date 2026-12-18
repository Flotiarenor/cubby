# docs/Releases

PyInstaller 打包、产物校验与发布脚本。根 [AGENTS.md](../../AGENTS.md) 的全局约定仍然适用。

## 文件

| 文件 | 用途 |
| --- | --- |
| `build-release.ps1` `build-release.sh` | 本地打包脚本（Windows / Linux） |
| `cubby.spec` `cubby-linux.spec` | 两份 PyInstaller 规格 |
| `spec_common.py` | 两份 spec 共享的唯一一份收集逻辑与 `HIDDEN_IMPORTS` |
| `web-only/` | 发布包里"只跑 HTTP 服务"的启动器：Windows `Cubby-Web.cmd`、Linux `cubby-web.sh`，由 `spec_common.web_only_launchers()` 按平台收进产物根目录，与可执行文件同目录。两者只做「找同目录的主程序 + 透传参数 + `--web-only`」：不 cd、不探测、不复制降级逻辑（降级判定在 `main.py`），也不改变 cwd（便携模式靠 exe 旁的 portable.txt）。加逻辑会与主程序行为漂移 |
| `cubby.iss` | Windows 安装器（Inno Setup 6）：把 `.build-dist/Cubby` 打成 per-user 安装包；CI 传 `/DAppVersion=<版本>` `/DSourceDir=<产物目录>` `/O<输出目录>`，产物是 `Cubby-Setup-<版本>.exe` |
| `ChineseSimplified.isl` | vendor 的 Inno Setup 官方简体中文语言包：Inno 自带的 `Languages\` 没有中文，向导与卸载器的中文全靠它。升 Inno 大版本时从上游同路径重新取，取回后补回文件顶部的来源说明，不要手改译文 |
| `installer-banner-100.png` `-125` `-150` 与 `installer-small-100.png` `-125` `-150` | 向导图：由 `tools/build_brand.py` 生成的 3 档 DPI（100% 的图像区是 202×386 与 58×58，125%/150% 按 Inno 的缩放表）；入仓成品，构建期不重新生成、不依赖字体 |
| `installer-notes.txt` | 安装前的说明页（`InfoBeforeFile`）：数据根在哪、1.4.0 升级要先跑迁移脚本、卸载默认保留数据；UTF-8 with BOM |
| `migrate-to-2.0.cmd` `migrate-to-2.0.ps1` | 1.4.0 → 2.0 的用户数据迁移脚本，作为 Release 资产发布：默认只预演，`--apply` 才落盘；源目录按 1.4.0 特征识别（至少两项）；`--move` 须显式 `--source`，且只有整次运行零失败零跳过时才删源，删前整份备份；旧 `plugins/` 默认不搬（里面混着内置插件副本，搬过去会盖掉 2.0 的内置插件） |
| `Cubby_<日期>.7z` `Cubby_<日期>.zip` `Cubby_<日期>.tar.gz` `Cubby/` | 本地构建产物，均在 `.gitignore` 中，不提交 |

## 规则

- **前端产物必须存在**：`spec_common.py` 在前端缺失时抛异常。不要改回 `if frontend_dist.exists():` 静默跳过——那会产出一个打开白屏的 exe，而构建过程全绿。
- **不打 `__pycache__` / `.pyc`**：不要用 `rglob('*')` 收文件。
- **不打运行时数据**：`data/`、`.config/`、`logs/` 属于用户数据，不进发行包。
- **`HIDDEN_IMPORTS` 必须齐全且只登记运行期 import**：插件运行期源码里出现的每一个 `shell.backend.*` 与第三方模块都要登记，第三方包同时写进 `requirements.txt`。漏登记的表现是"构建全绿、装好后那个插件整个不出现"；门禁是 `python tools/check_packaging.py`，设计理由见 `spec_common.py` 顶部注释。
- **`plugins/<插件>/tool/**` 不参与运行期依赖判定**：那里是交互式伴侣脚本（交互提示就是产品本身），`collect_data_files` 照常把它随包分发，但它的 import 不进 `HIDDEN_IMPORTS` 判定；扫描范围与 `tests/test_no_print_in_runtime.py` 的运行期口径一致。
- **插件后端用完整点分 import**：写 `from shell.backend.media_kernel import ...`（或 `import shell.backend.media_kernel`），并包在 `try/except ImportError` 里回退旧路径；不要写 `from shell.backend import media_kernel`。门禁会把 `from shell.backend import <name>` 展开成 `shell.backend.<name>` 再判定，`from shell.backend import *` 无法确定模块名，出现即报错。
- **用户数据不在安装目录**：非便携安装的数据根是 `%LOCALAPPDATA%\Cubby`（Linux 上是 `$XDG_DATA_HOME/cubby`），安装目录只放只读资源；便携模式由可执行文件旁的 portable.txt 显式声明，此时数据才落在可执行文件所在目录，便携产物运行过后不要直接压缩发布。
- **安装器只在 CI 里编译**：`cubby.iss` 由 iscc 编译，本地不需要安装 Inno Setup。编译、校验和与静默安装/卸载冒烟抽在 [`.github/actions/windows-installer`](../../.github/actions/windows-installer/action.yml) 里，`release.yml` 与 `package-smoke.yml` 共用同一份：改动 `package-smoke.yml` 列出的打包输入（含 `docs/Releases/web-only/**`）时打包冒烟就会真编一次，不必等到打 tag。升级靠固定 AppId 覆盖同一安装目录，用户数据在 `%LOCALAPPDATA%\Cubby`（不在安装目录里），因此升级不迁移数据，卸载默认保留它。
- **安装器的中文来自仓库内的语言包**：Inno Setup 自带的 `Languages\` 没有中文，向导、卸载器与"应用和功能"里的文案全靠 `ChineseSimplified.isl`。改动安装界面文案时，同步检查 `[Languages]`、`installer-notes.txt` 与这份语言包；不要改成引用 `compiler:Languages\...` 的路径，编译机上不存在那个文件。
- **卸载删除用户数据只发生在交互确认**：非静默卸载用默认"否"的询问框，静默卸载一律保留。任何"自动清理数据"的路径都必须显式且可审计，不能依赖消息框的默认按钮被自动按下。

## 何时必须追加一次真实构建

改动涉及 `docs/Releases/**`、`requirements*.txt`、`pyproject.toml`、`tools/check_packaging.py`、`tools/check_build_tree.py` 时：

```bash
python tools/check_packaging.py     # 检查收集规则
# …真实跑一次 PyInstaller…
python tools/check_build_tree.py    # 检查产物目录内容
```

`check_packaging.py` 查"收集规则对不对"，`check_build_tree.py` 查"真正跑完之后，产物里到底有没有该有的东西"。发布流程见 [docs/ci-and-release.md](../ci-and-release.md)。
