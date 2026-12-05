# The native GIF decoder: build it, or run without it.
# 本地 GIF 解码器：构建它，或者不带它运行。
#
# WHY IT IS OPTIONAL / 为什么它是可选的
#
# `frontend/qt/animation.py` decodes GIF frames on a worker thread so playback is
# only a pixmap swap. Without this library the widget falls back to `QMovie`,
# which decodes on the GUI thread: correct, but a screen full of animated
# stickers scrolls badly. Nothing breaks — the feature is a performance one.
#
# `frontend/qt/animation.py` 在工作线程解码 GIF 帧，使播放只是切换 pixmap。缺少
# 本库时控件回退到 `QMovie`，它在界面线程解码：功能正确，但满屏动图滚动会卡。
# 什么都不会坏——这项功能属于性能优化。
#
# THE C ABI / C 接口
#
# The library must export exactly these four symbols; `animation.py` binds them and
# `resources/gifdec.c` already implements them:
# 本库必须恰好导出下面四个符号；`animation.py` 绑定它们，而 `resources/gifdec.c`
# 已实现它们：
#
#     void *gif_open(const char *path, int *w, int *h, int *frames);
#     int   gif_frame_delay_ms(void *handle, int index);
#     int   gif_frame(void *handle, int index, uint8_t *rgba_out);
#     void  gif_close(void *handle);
#
# BUILD / 构建
#
#   Windows (MinGW-w64):  scripts/build-gifdec.ps1
#   Windows (MSVC):       scripts/build-gifdec.ps1 -Toolchain msvc
#   macOS:                scripts/build-gifdec.sh
#   Linux:                scripts/build-gifdec.sh
#
# The output lands in `resources/`, which the PyInstaller spec and
# `animation.library_path()` both search.
# 产物落在 `resources/`，PyInstaller spec 与 `animation.library_path()` 都会搜索
# 该目录。
#
# The C source itself is NOT copied into this repository yet: it lived at
# `app/utils/gifdec.c` in the previous release and is plain portable C with no
# Windows dependency, so porting it is a copy plus a build script. Until then,
# macOS and Linux run the `QMovie` fallback.
# C 源码尚未复制进本仓库：它在上一版本位于 `app/utils/gifdec.c`，是不依赖 Windows
# 的普通可移植 C，因此移植它只需复制加一个构建脚本。在那之前，macOS 与 Linux 运行
# `QMovie` 回退路径。

## Release packaging / 发布打包

`build.yml` (manual trigger) produces every installer from ONE bundle build per platform, so all the
formats ship the same binaries.

`build.yml`（手动触发）为每个平台只构建一次包，再由此产出所有安装格式，使各格式携带同一份二进制。

| File | What it is |
|---|---|
| `windows/GIFManager.iss` | Inno Setup script. The version arrives as `/DMyAppVersion=` from `gifmanager/__init__.py`, never as a literal. |
| `linux/AppRun` | AppImage entry point. |
| `linux/install-bin.sh` | Body of the self-extracting `.bin` (makeself). |
| `linux/PKGBUILD` | Arch package. `pkgver` is rewritten from `gifmanager/__init__.py`; the payload is staged beside it. |

The version has exactly one authority: `__version__` in `gifmanager/__init__.py`. Nothing here hardcodes a
number, so a release cannot be labelled with a version the code does not carry.

版本只有一个权威来源：`gifmanager/__init__.py` 中的 `__version__`。本目录没有任何文件硬编码版本号，因此
发布物不可能被标上一个代码并未携带的版本。

Local equivalents / 本地等价命令:

    make build-qml                        # the bundle CI packages / CI 打包的那个包
    python -m PyInstaller --noconfirm --clean packaging/GIFManagerQml.spec

## Signing the update manifest / 签名更新清单

`resources/update_signing_key.pem` is the PUBLIC Ed25519 key shipped with the app; the updater
verifies a signed `latest.json` against it before offering an update. The PRIVATE key must
never be committed: store its PEM as the `UPDATE_SIGNING_KEY` secret in GitHub Actions. The
release workflow signs when that secret exists and publishes an unsigned (integrity-only)
manifest otherwise; the UI states which one it verified.

`resources/update_signing_key.pem` 是随应用发布的 Ed25519 **公钥**；更新器在提供更新前用
它校验已签名的 `latest.json`。**私钥**绝不能提交：把它的 PEM 存为 GitHub Actions 的
`UPDATE_SIGNING_KEY` 密钥。发布 workflow 在密钥存在时签名，否则发布仅含完整性校验的未签名
清单；界面会说明它校验的是哪一种。

Generate a replacement pair with `python tools/generate_update_key.py`; it writes the public
key into `resources/` and the private key to `packaging/update_signing_key.private.pem`
(gitignored), which you then move into the secret store and delete locally.
用 `python tools/generate_update_key.py` 生成新的密钥对：公钥写入 `resources/`，私钥写入
`packaging/update_signing_key.private.pem`（已被 gitignore），随后把它放进密钥库并删除本地
文件。
