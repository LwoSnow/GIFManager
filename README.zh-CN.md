<p align="center"><img src="assets/logo.png" width="128" alt="GIFManager logo"></p>

<h1 align="center">GIFManager</h1>

<p align="center"><b>你的表情包、贴纸与动图库 —— 一个快捷键，直达任何应用。</b></p>

<p align="center">
  <b>简体中文</b> ·
  <a href="README.md">English</a>
</p>

<p align="center">
  <img alt="version" src="https://img.shields.io/badge/version-2.0.0-4a4a55?style=flat-square">
  <img alt="python" src="https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square">
  <img alt="qt" src="https://img.shields.io/badge/Qt-6.11-41cd52?style=flat-square">
  <img alt="platforms" src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-2ea44f?style=flat-square">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-blue?style=flat-square">
</p>

<p align="center"><img src="https://count.getloli.com/@Lwogifmanagerreadnums?theme=moebooru" alt="ReadNums"></p>

GIFManager 管的是那些你一天要发上百遍的图（反应动图、贴纸、普通 emoji，偶尔还有一句短
文案）。它们都在你自己的硬盘上。按一下全局快捷键，点一张卡片，内容就进了剪贴板，粘到刚才打字
的那个窗口里；Windows 上它还能替你把粘贴发出去，焦点留在原处。

没有账号。素材库就是你文件旁边的一个 SQLite 数据库，发送链路上不发一个网络请求。

2.0 把界面重写到了 Qt Quick 上：窗口、卡片、设置和菜单现在是同一套设计。第一次启动会接收
1.x 的素材库（连旧设置一起转换），见[升级与更新](#升级与更新)。

![素材库窗口](assets/screenshot.png)

## 它能做什么

**一个自己整理的素材库。** 图片分组放图，文字分组放文字，分组标签可以在栏里拖着换位置。
可以从文件或整个文件夹导入（递归），既能在对话框里选，也能直接把文件拖到窗口上。还不是 GIF
的图会在导入时自动转换：Pillow 保留动画 PNG/WebP 的每一帧，MJPEG 序列被拆分再重组，超大图缩
到聊天软件肯接受的尺寸。ffmpeg 是可选的，只处理 Pillow 解不了的格式；视频文件不导入。Windows
上导入对话框还会列出本机每个 QQ 账号的个人表情，一键就能把整个账号搬进来。

**搜索、排序、整理。** 边打边搜当前分组，命中的地方会高亮：文字贴纸里和图片名称条上都算。
排序可以按导入时间、名称，或按你实际发送的次数；最后这个是真统计的。维护也在同一个窗口：
*全库转 GIF* 把旧的 PNG/JPEG/WebP 贴纸重新编码成 GIF，顺带缩小超大 GIF，按分组推进，有进度也
能取消 —— 它会替换原文件，替换后不可撤销；*一键整理* 按窗口宽度把当前分组重新均匀分列，同一个
菜单里还能按名称、时间或使用频率排序。在"全部"视图里删一张存在于多个分组的图时（那里重复项
折叠成一张卡），它会先问你要删哪几个分组里的副本。

**不离开键盘就能发出去。** 快捷键可以是一个单独的键（`F10`），也可以是组合键
（`Ctrl+Alt+F8`）。单键是故意支持的：托盘工具就这么一条快捷键，再逼你按修饰键，只会更难按，
也不会更安全。点一下，剪贴板里放进图片本身、它的文件路径或它的文字，取决于这张贴纸是什么、
你选了哪种模式；放图片时，剪贴板里同时有 `image/gif` 原始字节、首帧位图和 URL，QQ、微信会把它
当图片粘贴，超大的 GIF 会先生成一份缩小的临时副本。打开自动粘贴后，粘贴按键会发回你之前所在的
那个窗口；它能认出来的密码输入框，它不会往里打字。

**托盘、热键、第二次启动。** 托盘图标负责显示与隐藏窗口、打开设置、检查更新、全库转 GIF 和
退出。关窗口是隐藏到托盘并弹个气泡，程序因此不会变成一个找不回来的进程；没有托盘的环境里关掉
就是真退出。Windows 和 Linux 上再启动一次不会开出第二个副本：Windows 经一个小文件邮箱把
`--toggle`、`--show`、`--hide`、`--quit` 交给正在运行的那份，Linux 走 UNIX 套接字 —— 合成器
的按键绑定也走这个套接字。

**整库编辑，不是一张张改。** 编辑模式把网格变成选择面：点一下切换一张，拖动涂抹选中一片，全选
或全不选，然后一次性删除或移动，确认框里带数量。不在编辑模式时，卡片可以拖着换顺序：光标落在
哪条带决定这次是"插到两张之间"还是"和某一张对调"，松手前有指示线告诉你是哪一种。按住 `Ctrl`
把卡片拖出窗口，它就变成一次原生文件拖拽，可以直接扔到桌面或聊天窗口里。文字分组是独立的多列
瀑布流，`Ctrl+V` 会把剪贴板里每一行变成一条文字贴纸，编辑器也支持多行。

**安静是默认的。** 深色、浅色主题选中那一刻就生效，语言和全局热键也一样。HarmonyOS Sans SC
六个字重随包发布，网格和对话框在哪台机器上量出来都一样，不管那台机器装了什么字体。配色故意
压低：基础表面彼此只差几个百分点，选中的卡片是窗口里唯一"响"的东西 —— 一天开几十次的窗口
没资格吵。无边框，记住上次分组和窗口位置，可以置顶，可以随系统启动。设置是一个窗口六个标签
（通用、发送、快捷键、文字、性能、关于）。"关于"里是版本与平台、作者、仓库、许可协议，以及两个
维护按钮（检查更新、清除日志）；完整快捷键表在"快捷键"标签的页脚。

**上千张贴纸也不卡。** 帧在工作线程池里解码，绝不在负责绘制的那条线程上，并按像素预算缓存；
只有屏幕上的动画在播。解码队列最新优先，已经滚过的请求直接丢掉，所以在很大的分组里快速滑动时，
当前这一行不用排在你早就不看的行后面干等。`Ctrl+滚轮` 在窗口里调卡片大小，`Alt+滚轮` 在 Windows
的其他应用上也行。滚动是缓动的，灵敏度可调。

## 平台支持

| | Windows | Linux | macOS |
|---|---|---|---|
| 界面（Qt Quick） | ✅ | ✅ Wayland 已实测 | ⚠️ 未测试 |
| 无边框窗口、圆角 | ✅ DWM | ✅ | ⚠️ 未测试 |
| 全局快捷键 | ✅ `RegisterHotKey` | ⚠️ Wayland 需在合成器绑 `--toggle` · X11 抓取未实测 | ❌ 未实现 |
| 剪贴板：图片、路径、文字 | ✅ | ✅ | ⚠️ 未测试 |
| 自动粘贴 | ✅ `SendInput`，跳过密码框 | ⚠️ X11 需要 `xdotool` · Wayland 禁止 | ⚠️ 未测试 |
| 托盘图标 | ✅ | ✅ 需要 StatusNotifier 宿主 | ⚠️ 未测试 |
| 开机自启动 | ✅ 注册表 | ✅ XDG autostart | ⚠️ 未测试 |
| 阻止第二次启动 / 转发命令 | ✅ 互斥量 + 文件邮箱 | ✅ UNIX 套接字 | ❌ 会再开一个 |
| QQ 一键导入 | ✅ NT QQ 布局 | ❌ | ❌ |
| 按应用的 GPU 偏好 | ✅ Windows 图形设置 | ❌ | ❌ |

发布出来的包在 Windows 和 Arch + niri（Wayland）上跑过。Wayland 上有两个坑。全局快捷键归
合成器所有，程序没法自己注册，得把一个键绑到 `gifmanager --toggle`，`packaging/niri-binds.kdl`
里有能用的例子。第二次启动的命令通道就是为这条路存在的，它也因此是 Linux 的原生能力。另一个
坑是桌面条目：必须装成 `gifmanager.desktop`，XDG 门户要按这个名字找到应用才肯发 app id；
`scripts/install-desktop-entry.sh` 负责这件事。

X11 那条路径写了，但抓取没有在真实 X11 会话里验证过；Linux 上真正跑过的检查是对着源码树跑的，
`.deb`、AppImage、`.bin` 和 Arch 包还没有在发行版上启动过。Wayland 上验证过的剪贴板复制只有文件
路径和纯文本，图片模式还没在那里试过。

macOS 后端存在、能编译，原生库的构建路径也留好了，但没人在 Mac 上跑过 —— CI 没有，人工也没有。
第一次运行请当成测试。

## 安装

发布包由 `.github/workflows/build.yml` 手动构建，挂在 Release 页面上。

| 平台 | 文件 | 用法 |
|---|---|---|
| Windows | `GIFManager-Setup-<版本>.exe` | Inno Setup 安装器，默认按用户安装 |
| Windows | `GIFManager-<版本>-win64.zip` | 便携版：解压即用，数据留在可执行文件旁边 |
| Debian/Ubuntu | `gifmanager_<版本>_amd64.deb` | `sudo apt install ./gifmanager_*.deb` |
| 任意 Linux | `GIFManager-<版本>-linux-x86_64.AppImage` | `chmod +x` 后直接运行 |
| 任意 Linux | `GIFManager-<版本>-linux-x86_64.bin` | 自解压安装器，`--help` 看选项 |
| Arch | `gifmanager-<版本>-1-x86_64.pkg.tar.zst` | `sudo pacman -U` |

Windows 只有 64 位：随包的 Qt 库是 x86-64 的。发布包里该有的都在：Qt、字体、图标、翻译，还有
Rust 图像管线。

从源码跑只需要虚拟环境、一个 requirements 文件和一个入口：

```bash
git clone https://github.com/LwoSnow/GIFManager.git
cd GIFManager

python -m venv .venv
# Windows：py -3.12 -m venv .venv   （用 3.12，别用 PATH 上的 python）
source .venv/bin/activate           # Windows：.venv\Scripts\activate

pip install -r requirements.txt
pip install -e .                    # 可选：装出 gifmanager / gifmanager-qml 命令
python -m gifmanager
```

虚拟环境请用 3.12，虽然包本身只要 3.10：Pillow 的 wheel 是按 3.12 钉死的，从 PATH 上抓来的
3.14 会报一个 `_imaging` 导入错误，完全不提版本不对。`make env` 会先把它查出来并给出修复命令。
`python -m gifmanager` 直接从源码树启动界面；`gifmanager` 和 `gifmanager-qml` 两个命令来自上面
那步可编辑安装。

源码树跑没有预编译的原生解码器：`make native`（Windows 上是 `scripts/build-native.ps1`，其他系统
是 `scripts/build-native.sh`）构建 Rust 管线，加 `--install` 会把它放进 `resources/` 让程序找得到。
没有它，GIF 卡片停在首帧。发布包已经带上了。

## 数据存放在哪

`emoji.db`、`emojis/<分组>/` 里的文件和 `settings.json` 放在同一个目录里。用哪个目录，看你
怎么启动程序：

| 怎么启动 | Windows | Linux | macOS |
|---|---|---|---|
| 从源码跑 | `%APPDATA%\GIFManager` | `~/.local/share/GIFManager` | `~/Library/Application Support/GIFManager` |
| 打包版 | 可执行文件旁的 `data\` | 可执行文件旁的 `data/` | 可执行文件旁的 `data/` |

打包版把素材库放在可执行文件旁边；那个位置只读时（AppImage 挂载点、装到系统目录的情况），退回
到表里「从源码跑」那一行的用户目录。Windows 安装器默认装到 `%LOCALAPPDATA%\Programs\GIFManager`，
所以它的素材库落在 `…\GIFManager\data`。日志不跟着动：Windows 是
`%LOCALAPPDATA%\GIFManager\logs`，Linux 是 `~/.cache/GIFManager/logs`，macOS 是
`~/Library/Logs/GIFManager`。

`GIFMANAGER_DATA_DIR` 覆盖素材库目录，日志不受影响，想并行跑两套配置或塞进 U 盘就靠它。素材库
放在按用户目录里，卸载不会动它；放在安装目录里，删掉那个文件夹时也就一起没了。

## 升级与更新

**第一次启动会接收旧素材库。** 1.x 把数据库写在程序目录下的 `data\`（便携版）或
`Documents/GIFManager`（安装版），源码运行写在自己的 `data\` 里；这个版本会去这些地方找，把图片
硬链接进新的数据目录、把数据库复制过去。什么都不移动，旧目录照常可用；进度窗口可以取消，文件
少于 200 个时不弹窗。

**新数据目录里已经有数据库时**，旧素材库改为一次性的*合并*提示，不再自动接收。两种情况的回答都会
按目录记下来，不会反复问。

**旧设置跟着一起转。** 1.x 把偏好存在 Windows 注册表里；这个版本会在 `settings.json` 还不存在时
读一次注册表，写进新文件：主题、语言、发送模式、卡片缩放、悬停放大倍数、全局热键都在内。其余
设置从默认值开始。Linux 上本来就没有注册表可继承。

**也可以手工搬：** 把 `emoji.db` 和 `emojis/` 文件夹复制到新数据目录，或者把
`GIFMANAGER_DATA_DIR` 指向旧目录，素材库原样打开。

**更新。** 托盘菜单和"关于"标签里都有"检查更新"，自动检查可以关掉。带 Ed25519 签名的清单会用
随包公钥验签；清单没有签名时只核对校验和，对话框会说明这次是哪种情况。项目自己的清单不可达时，
检查会退回 GitHub Releases API。

## 构建安装包

```bash
make build-qml      # 在 dist/GIFManager 生成 PyInstaller onedir 包
```

`make build` 是它的别名：QML 是唯一的前端，已退役的 Qt Widgets 外壳已经删掉。发布 workflow 只在
你手动触发时运行：每次推送都出一个安装包只是噪音，跑一轮还要大半个小时。它按平台构建 Rust
管线、打进包里，版本号从 `gifmanager/__init__.py` 读，所以产物永远不会被标上一个代码并未携带的
号码；每个平台只构建一次包，再包成上表里的全部格式。勾上 `create_release` 就会带着这些产物发一个
draft release。

把这个工作目录推上去不等于发布：里面有两个虚拟环境、Rust 构建产物，还有几个测试留下的杂项
文件，加起来约 1.9 GB，没人需要。`make-archive.bat` 用 `git archive` 生成干净的 zip，只导出被
跟踪的文件，并跳过不该上传的东西。上传 zip 的内容，不是这个文件夹的内容。

## 参与开发

```bash
make check      # 环境、分层、风格、翻译、批处理文件、Makefile、单元测试
make smoke      # 离屏冒烟测试套件；需要先装好 Qt
make run-qml    # 从源码运行界面
```

虚拟环境没激活时要把解释器传进去：`make check PYTHON=.venv/Scripts/python.exe`，其他系统用
`PYTHON=.venv/bin/python`。`make` 指的是 GNU Make，Windows 上要 MSYS2 或 Git Bash，因为配方用的是
POSIX shell 语法（`QT_QPA_PLATFORM=offscreen python …`），`cmd.exe` 跑不了。`check` 把其他检查
依次跑一遍，`smoke` 把自己的脚本依次跑一遍。

`make check` 不是装饰，每一项都拦下一种具体的错：

| 检查 | 它拒绝什么 |
|---|---|
| `tools/check_environment.py` | 导入失败的 Pillow；解释器不是 wheel 验证过的 3.12 时给警告 |
| `tools/check_layers.py` | `core` 导入 Qt，或前端逻辑向下泄漏 |
| `tools/check_style.py` | 超过 100 列的行、制表符、行尾空白、注释块里没有中文 |
| `tools/sync_language_keys.py` | 某张翻译表缺少另一张表已有的键 |
| `tools/check_batch_encoding.py` | 不是 ASCII + CRLF 的 `.bat` |
| `tools/check_makefile.py` | 配方行用空格缩进的 Makefile —— 所有目标会一起不可用 |
| `make test` | 坏掉的导入或丢了一行数据；154 个单元与集成测试，Qt 走离屏 |

CI 在打包任何东西之前跑分层、风格、翻译和单元测试，外加 QML 冒烟。`make smoke` 更长：17 个
脚本，覆盖启动器、设置窗口、素材库模型、导入、播放、单实例、Wayland 协议逻辑和 UI 令牌。
`make probe-services` 单独拎出来，因为它要真实桌面：离屏平台没有托盘，也没有热键可注册。

`docs/` 里放着更长的说明：分层和 QML 前端怎么搭的（`ARCHITECTURE.md`、`QML_FRONTEND.md`）、
各平台怎么配和怎么排查（`RUNNING.md`）、Linux 报告（`LINUX_STATUS.md`）。注释、提交和 PR 的约定
写在 `CONTRIBUTING.md`。

界面提供英文与简体中文，在 *设置 → 通用 → 语言* 里切换。翻译就是 `resources/language/` 下的普通
JSON 表（每张 399 个键）；要加一种语言，把 `en_US.json` 复制成 `<区域>.json`，只翻译值，不改键，
然后运行 `python tools/sync_language_keys.py`。设置页按文件名列出语言，显示名由语言表自己声明，
放进去立刻能选。

## 许可与致谢

**MIT**，见 [LICENSE](LICENSE)。可以随意使用、fork、发布。

HarmonyOS Sans SC 六个字重随包放在 `resources/fonts/`，按其字体自身的许可条款再分发；许可文本
没有随包，fork 里要重新分发这些字体，得自己补上一份。组件集参考
[SWB-QML-UI](https://github.com/xxmzwf/SWB-QML-UI)（MIT）与 shadcn 的观感，照着移植到了 QML，
没有直接链接，因为 PySide6 不自带 Qt 的 CMake 包。交互细节来自 Apple 的 *Designing Fluid
Interfaces* 与 Emil Kowalski 关于界面打磨的写作：按下即反馈、可中断的运动、用对比度表达状态、
字体的光学字距。

## 贡献者

<p align="left">
  <a href="https://github.com/LwoSnow" title="LwoSnow">
    <img src="https://github.com/LwoSnow.png" alt="LwoSnow" width="48" height="48" style="border-radius:50%" />
  </a>
  <a href="https://github.com/Sunroin9" title="Sunroin9">
    <img src="https://github.com/Sunroin9.png" alt="Sunroin9" width="48" height="48" style="border-radius:50%" />
  </a>
</p>

**LwoSnow** · **Sunroin9**
