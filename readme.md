<div align="center">

# 格子铺（Cubby）

**一个窗口，装下你的图片、漫画、音乐和文档**

本地优先 · 插件化 · 数据与程序分离

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-lightgrey.svg)](#下载与安装)
[![Release](https://img.shields.io/github/v/release/Flotiarenor/Cubby?color=green)](https://github.com/Flotiarenor/Cubby/releases)

[下载](#下载与安装) · [内置插件](#内置插件) · [常见问题](#常见问题) · [开发者文档](./docs/development.md)

![格子铺主界面](./docs/images/readme/01-hero.webp)

</div>

## 这是什么

格子铺是把散在本机各处的东西收进同一个窗口：图片相册、漫画书架、音乐与视频库、文档阅读器。

它本体是一个窗口和插件容器，**媒体与文档业务能力由插件提供**——内置 8 个插件随发行包提供，装上即用；壳负责窗口、设置、更新检查、数据根与文件服务安全等基础能力；第三方插件放进用户数据目录下的 `plugins/` 就加载。

- **文件留在你自己机器上**：程序默认只监听 `127.0.0.1`，本身不需要任何账号；除你主动使用的在线功能（网易云音乐、Pixiv 同步、文档朗读的 edge-tts 或自建 / 云端 OpenAI 兼容端点、团体组网的公网 IPv6 文件共享，以及「关于」页的检查更新）外，不向外部服务器发送数据。
- **升级不用搬数据**：配置、索引与缓存在独立的用户数据目录（Windows `%LOCALAPPDATA%\Cubby`、Linux `$XDG_DATA_HOME/cubby`（未设置时为 `~/.local/share/cubby`）），安装版的程序目录只放只读资源；换版本只替换程序，数据留在原处。要带着数据走时用便携版，并在程序旁放一个 `portable.txt`。

## 内置插件

| 插件 | 能做什么 |
| --- | --- |
| **图片相册** `image-viewer` | 多个图片目录、按文件夹聚合的相册、混合瀑布流、时间线（按相册 / 按图片）与幻灯片浏览 |
| **相册清理** `image-cleaner` | 挂在图片相册里：扫描全部相册中的重复 / 相似图片 |
| **Pixiv 同步** `pixiv-sync` | 挂在图片相册里：同步下载关注画师的新作与收藏画作 |
| **漫画中心** `manga-library` | 书架浏览、章节阅读、收藏与最近阅读，以及下载任务管理 |
| **媒体播放器** `media-player` | 音乐/视频专辑、最近播放、混编歌单、歌词沉浸页、EQ 与全屏播放 |
| **网易云音乐** `netease-music` | 挂在媒体播放器里：基于网易云官方cli的在线音乐播放接口 |
| **文档阅读** `document-reader` | 本地文档目录的读写与朗读 |
| **团体组网** `group-mesh` | 无中心团体组网：身份、团体名单、共享节点与加密传输 |

图片相册、漫画中心、媒体播放器、文档阅读、团体组网在左侧导航栏里各有入口；相册清理、Pixiv 同步、网易云音乐是 **Companion 插件**，没有独立导航项，入口挂在宿主插件内部——比如在图片相册里打开「相册清理」或「Pixiv 同步」，在媒体播放器里切到网易云音乐。

![图片相册](./docs/images/readme/02-gallery.webp)

![图片相册 · 显示与排序设置：Pixiv 排序与作者视图的二次排序](./docs/images/readme/09-pixiv-sort.webp)

## 界面速览

![漫画中心](./docs/images/readme/03-manga.webp)

![媒体播放器 · 音乐专辑](./docs/images/readme/04-media.webp)

![媒体播放器 · 视频与宽屏](./docs/images/readme/10-media-video.webp)

![文档阅读](./docs/images/readme/05-reading.webp)

![相册清理](./docs/images/readme/08-cleaner.webp)

## 接上在线服务

两个 Companion 插件把在线内容接进本地库：**Pixiv 同步**把关注画师的新作与收藏画作下载进图片相册（按画师聚合成子相册，重复作品按 Pixiv 作品 ID 自动跳过）；**网易云音乐**在媒体播放器里提供每日推荐、推荐歌单与我的歌单。

![Pixiv 同步](./docs/images/readme/11-pixiv-sync.webp)

## 下载与安装

到 [Releases](https://github.com/Flotiarenor/Cubby/releases/latest) 下载对应平台的产物：

| 平台 | 产物 | 启动方式 |
| --- | --- | --- |
| Windows x64（推荐） | `Cubby-Setup-<版本>.exe` | 双击安装，从开始菜单启动 |
| Windows x64（便携版） | `Cubby-windows-x64.zip` | 解压后双击 `Cubby.exe` |
| Linux x64 | `Cubby-linux-x64.tar.gz` | 解压后 `cd Cubby && ./Cubby`：有系统 WebKitGTK 时开桌面窗口，缺时自动退回 `--web-only` 并打印访问地址 |

每次发布同时提供 `.sha256` 校验文件，可用于核对下载是否完整：

```powershell
# Windows：与同名的 .sha256 文件比对，输出 True 表示一致
$expected = (Get-Content .\Cubby-Setup-<版本>.exe.sha256).Split(' ')[0]
(Get-FileHash .\Cubby-Setup-<版本>.exe -Algorithm SHA256).Hash -eq $expected
```

```bash
# Linux
sha256sum -c Cubby-linux-x64.tar.gz.sha256
```

**安装版（Windows）三步走**：

1. 下载 `Cubby-Setup-<版本>.exe`；
2. 双击安装（装到当前用户，不需要管理员权限）；
3. 从开始菜单启动。升级时重复前两步即可，覆盖同一个安装位置，**你的数据不用搬**。

**压缩包（Windows zip / Linux tar.gz）三步走**：

1. 下载对应压缩包；
2. **完整解压**到你有写权限的目录（例如 `D:\Cubby`、`~/cubby`）；
3. 运行可执行文件。Linux 用 `cd Cubby && ./Cubby` 打开桌面窗口（缺系统 WebKitGTK 时自动退回 `--web-only` 并打印访问地址）；Windows 双击 `Cubby.exe`。

> Linux 的桌面窗口由系统的 GTK 3 与 WebKitGTK 提供，下载包里不含这两套库。启动时检测不到
> 它们会打印安装命令并退回 `--web-only`，浏览器打开日志里的地址即可；安装命令按发行版：
> Debian/Ubuntu 执行 `sudo apt install gir1.2-gtk-3.0 gir1.2-webkit2-4.1`；Fedora 执行
> `sudo dnf install gtk3 webkit2gtk4.1`；Arch 执行 `sudo pacman -S webkit2gtk-4.1`。

> Windows 便携版默认也把数据写在用户数据目录。想让数据跟随程序目录（U 盘、多份副本），
> 在 `Cubby.exe` 旁新建一个空的 `portable.txt` 再启动。完整规则见
> [安装与更新](./docs/install-and-update.md)。

**只跑服务（不开窗口）**：Windows 安装版与 zip、Linux tar.gz 里，主程序同目录还有一个只起
HTTP 服务的启动器——Windows 双击 `Cubby-Web.cmd`，Linux 运行 `./cubby-web.sh`。参数原样透传
（例如 `Cubby-Web.cmd --port 9000` 或 `./cubby-web.sh --port 9000`），浏览器打开它打印的地址
即可；安装版不为它建开始菜单快捷方式，需要时到安装目录运行。两个脚本只做「找同目录的主程序
+ 透传参数 + `--web-only`」，不探测、不复制降级逻辑；要桌面窗口仍然运行 `Cubby.exe` / `./Cubby`。

两个必须提前知道的事：

- 程序把配置、索引与缓存写在**用户数据目录**（Windows `%LOCALAPPDATA%\Cubby`、Linux `$XDG_DATA_HOME/cubby`（未设置时为 `~/.local/share/cubby`）），不在安装目录里，所以升级或换版本不用搬数据。**别把跑过便携模式或从源码运行的目录再打包发给别人**——那里会有你的配置和数据。
- 官方发布包（CI 构建）的 Windows 可执行文件用项目自签名证书签名；这不是公开 CA 证书，别的电脑上仍显示未知/不受信任的发布者，Windows 首次运行可能被 SmartScreen 拦下：点「更多信息」→「仍要运行」。本地或 fork 自行构建的产物不签名。

### 从 1.4.0 升级

1.4.0 的数据默认放在**程序目录旁边**（`.config/` 与 `data/`；程序目录不可写时回退到
`%APPDATA%\OmniBox`），而 2.0 只读用户数据根 `%LOCALAPPDATA%\Cubby`，**不会自动读取 1.x 的数据**，
因此换版本后要跑一次迁移：

1. 装 2.0 安装器；
2. 下载同一 Release 里的 `migrate-to-2.0.cmd` 与 `migrate-to-2.0.ps1`，放进旧版本目录或它的旁边，双击 `.cmd` 先看一遍清单（默认只预演），确认无误后加 `--apply` 落盘；
3. 启动 2.0，设置、令牌与索引都在 `%LOCALAPPDATA%\Cubby` 里。

脚本默认不搬旧 `plugins/`（1.4.0 那层混着内置插件副本，整目录搬过去会盖住 2.0 自带的版本），
也从不移动媒体库原文件。参数、备份行为与退出码见[安装与更新](./docs/install-and-update.md)的
「从 1.4.0 迁移数据」。

## 用浏览器访问（NAS / 服务器 / 局域网）

不想开桌面窗口时，可以只跑后端，用浏览器访问：

```bash
python main.py --web-only        # 默认 http://127.0.0.1:18080
```

`/api`、`/file`、`/thumbs` 等数据路由受访问令牌保护：令牌在首次启动时生成并写入数据目录下的 `.config/auth_token.txt`（从源码运行时就是项目根的 `.config/`，重启不变），浏览器页面会自动种下 HttpOnly Cookie，外部脚本调用时带上请求头即可：

```bash
curl -H "X-Cubby-Token: $(cat .config/auth_token.txt)" \
     -X POST http://127.0.0.1:18080/api/system_get_config
```

> 需要公网访问时，请经 nginx 之类的反向代理自行加一层 HTTPS 与访问控制；不要把令牌文件和端口直接暴露到不受信任的网络。

## 安装与卸载插件

1. 把插件文件夹放进用户数据目录下的 `plugins/`（从源码运行时是项目根目录的 `plugins/`）；
2. 重启应用，插件出现在导航栏里；
3. 删除文件夹重启即卸载插件

插件由第三方提供，安装后与主程序拥有同样的权限：它和程序一起运行，能在你这台机器上读写文件、访问网络。只安装来源可信的插件，装之前先确认它从哪里来。想了解具体机制，见[插件开发指南](./docs/plugin-guide.md)的「插件是受信代码」。

插件可以自带纯 Python 依赖（放在其 `backend/libs`），不装进主环境，删除目录即卸载干净。

## 常见问题

**需要联网吗？**
相册、漫画、媒体库、文档阅读都是纯本地功能，断网可用。联网只发生在你主动使用在线功能时：网易云音乐与 Pixiv 同步访问各自的在线服务，文档朗读把待读文本发往 edge-tts 语音端点或你配置的 OpenAI 兼容端点，「关于」页的检查更新访问 GitHub Releases API。

**我的数据存在哪里？怎么备份或迁移？**
配置与背景图库在 `.config/`、索引与缓存在 `data/`、用户自装插件在 `plugins/`、检查更新的下载暂存
在 `updates/`，都在**用户数据目录**下：Windows 是 `%LOCALAPPDATA%\Cubby`，Linux 是
`$XDG_DATA_HOME/cubby`（未设置时为 `~/.local/share/cubby`）。安装目录里没有你的数据，升级不用搬。

- **备份**：关掉程序，把整个数据目录拷走。`.config/` 内含本机访问令牌，分享给别人前先删掉。
- **迁移到另一台机器**：把数据目录放到同样的位置，或用环境变量 `CUBBY_HOME` 指向它。
- **便携模式（跟着程序走）**：在 `Cubby.exe` 旁放一个空的 `portable.txt`，数据就落在程序目录旁，整个目录拷走即迁移。

解析顺序与设计取舍见 [安装与更新](./docs/install-and-update.md)。

**会改动我的原始文件吗？**
相册、漫画库、媒体库都只是按目录建立索引，不改动原文件；程序产生的索引与缩略图缓存在 `data/` 下，可在「设置 → 数据与缓存」里查看占用并清空。

**支持 macOS 或手机吗？**
目前只发布 Windows 与 Linux 产物。Web 模式可以用手机浏览器打开，但界面是按桌面尺寸设计的。

**界面能改成什么样？**
「设置 → 外观」提供浅色/深色、界面圆角、导航栏宽度、**各插件内边栏宽度**、动效开关，以及 13 项 CSS 变量级颜色自定义；改动会自动同步到所有插件页面。「设置 → 背景」是独立的一节：从图片库里选一张壁纸，调显示方式（cover / contain / fill / none / free，即填充 / 适应 / 拉伸 / 居中 / 自由）、位置、缩放与镜像（位置滑块只在自由模式出现），再用玻璃效果决定面板透出多少。

![设置 - 外观](./docs/images/readme/06-settings.webp)

![设置 - 背景](./docs/images/readme/12-background.webp)

![自定义背景图 + 半透明壳](./docs/images/readme/13-glass.webp)

![深色主题](./docs/images/readme/07-dark.webp)

**为什么功能都拆成插件？**
主程序负责窗口、导航、插件加载、更新检查、数据根与文件服务的路径安全，媒体与文档业务能力下沉到插件：插件与主程序独立开发、独立构建，前端技术栈自由（Vue、React 或纯 HTML 都行）；插件加载失败会被记录并在状态页展示，不会阻塞其它插件加载。

## 开发者

- [开发文档](./docs/development.md)：架构概览、从源码运行、调试、打包发布与 CI 门禁
- [安装与更新](./docs/install-and-update.md)：数据根与安装目录的分离、Windows 安装器、Linux 分发与检查更新的边界
- [插件开发指南](./docs/plugin-guide.md) / [插件界面指南](./docs/plugin-ui-guide.md)
- [插件页面架构](./docs/plugin-page-architecture.md)：壳渲染的品牌/导航/顶栏/搜索/状态/分隔条，content iframe 只装内容，附属插件的 native 面板由壳渲染
- 插件页面骨架验收：`python tools/plugin_ui_audit.py`（需已构建的前端、Chrome 与 selenium，见 [tools/AGENTS.md](./tools/AGENTS.md)）
- 一键生成插件骨架：`python tools/new_plugin.py my-tool`

## 许可证与反馈

本项目基于 **Apache License 2.0** 开源，详见 [LICENSE](./LICENSE)，版权声明见 [NOTICE](./NOTICE)。

问题与建议请提 [Issue](https://github.com/Flotiarenor/Cubby/issues)，欢迎 PR。

文档截图里出现的作品和缩略图版权归各原作者所有，仅作界面演示之用。作者本人或权利人如不希望作品出现在本文档中，提 Issue 说明是哪一张，维护者会立即撤下并重拍；出处登记与移除通道见 [docs/images/README.md](./docs/images/README.md)。
