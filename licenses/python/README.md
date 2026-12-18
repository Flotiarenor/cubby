# licenses/python

本目录是随应用分发或打包使用的 Python 依赖的许可原文，按发行包 `<name>-<version>/` 归档。
文件从已安装环境的发行包元数据（`.dist-info/licenses/` 等目录）原样复制，未改写。

声明清单的统一入口是仓库根 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)；目录总览见 [../README.md](../README.md)。

| 发行包 | 版本 | 元数据许可 | 本目录文件 |
| --- | --- | --- | --- |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT | `LICENSE.txt`、`vendor/llhttp/LICENSE` |
| blinker | 1.9.0 | License :: OSI Approved :: MIT License | `LICENSE.txt` |
| bottle | 0.13.5 | MIT | `LICENSE` |
| certifi | 2026.11.20 | MPL-2.0 | `LICENSE` |
| cffi | 2.1.1 | MIT-0 | `LICENSE` |
| chardet | 7.7.0 | 0BSD | `LICENSE` |
| charset-normalizer | 3.5.3 | MIT | `LICENSE` |
| click | 8.5.1 | BSD-3-Clause | `LICENSE.txt` |
| clr_loader | 0.3.1 |  | `LICENSE` |
| colorama | 0.4.6 | License :: OSI Approved :: BSD License | `LICENSE.txt` |
| cryptography | 50.0.1 | Apache-2.0 OR BSD-3-Clause | `LICENSE`、`LICENSE.APACHE`、`LICENSE.BSD` |
| edge-tts | 7.4.2 | LGPL-3.0-only AND MIT | `LICENSE`、`gpl-3.0.txt` |
| Flask | 3.1.3 | BSD-3-Clause | `LICENSE.txt` |
| idna | 3.22 | BSD-3-Clause | `LICENSE.md` |
| itsdangerous | 2.2.0 | License :: OSI Approved :: BSD License | `LICENSE.txt` |
| Jinja2 | 3.1.6 | License :: OSI Approved :: BSD License | `LICENSE.txt` |
| keyring | 25.7.0 | MIT | `LICENSE` |
| markdown-it-py | 4.4.0 | License :: OSI Approved :: MIT License | `LICENSE`、`LICENSE.markdown-it` |
| MarkupSafe | 3.0.4 | BSD-3-Clause | `LICENSE.txt` |
| mdurl | 0.1.2 | License :: OSI Approved :: MIT License | `LICENSE` |
| multidict | 7.3.0 | Apache-2.0 | `LICENSE` |
| mutagen | 1.48.1 | GPL-2.0-or-later | `COPYING` |
| natsort | 8.4.0 | MIT | `LICENSE` |
| noiseprotocol | 0.3.1 | MIT | `LICENSE` |
| pillow | 13.0.0 | MIT-CMU | `LICENSE` |
| proxy_tools | 0.1.0 | MIT | dist-info 未附许可文件（元数据声明 MIT） |
| pycparser | 3.12 | BSD-3-Clause | `LICENSE` |
| pycryptodome | 4.8.0 | BSD-2-Clause AND Unlicense AND MIT | `LICENSE.rst`、`src/mldsa-native/LICENSE`、`src/mlkem-native/LICENSE` |
| pyinstaller | 6.22.3 | GPLv2-or-later with a special exception which allows to use PyInstaller to build and distribute non-free programs (including commercial ones) | `COPYING.txt` |
| pythonnet | 3.2.1 | MIT | `AUTHORS.md`、`LICENSE` |
| pywebview | 6.2.1 | BSD 3-Clause License  Copyright (c) 2014-2017, Roman Sirokov All rights reserved.  Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:  * Redistributions of source code must retain the above copyright notice, this   list of conditions and the following disclaimer.  * Redistributions in binary form must reproduce the above copyright notice,   this list of conditions and the following disclaimer in the documentation   and/or other materials provided with the distribution.  * Neither the name of the copyright holder nor the names of its   contributors may be used to endorse or promote products derived from   this software without specific prior written permission.  THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE. | `LICENSE` |
| requests | 2.34.2 | Apache-2.0 | `LICENSE`、`NOTICE` |
| typing_extensions | 4.16.0 | PSF-2.0 | `LICENSE` |
| urllib3 | 2.8.1 | MIT | `LICENSE.txt` |
| Werkzeug | 3.1.9 | BSD-3-Clause | `LICENSE.txt` |

说明：
- `pyinstaller` 是构建工具，不是运行时依赖，但其许可文本同样随本目录记录。
- 发行包元数据未提供许可文件的（如 `proxy_tools`），在此明确标注，不臆造文本。
- 更新依赖后重新从 `dist-info` 收集许可原文并核对本表；`tests` 不把该目录作为运行时依赖检查范围。
