<p align="center"><img src="assets/logo.png" width="128" alt="GIFManager logo"></p>

<h1 align="center">GIFManager</h1>

<p align="center"><b>Your emoji, sticker and GIF library — one keystroke away from any application.</b></p>

<p align="center">
  <a href="README.zh-CN.md">简体中文</a> ·
  <b>English</b>
</p>

<p align="center">
  <img alt="version" src="https://img.shields.io/badge/version-2.0.0-4a4a55?style=flat-square">
  <img alt="python" src="https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square">
  <img alt="qt" src="https://img.shields.io/badge/Qt-6.11-41cd52?style=flat-square">
  <img alt="platforms" src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-2ea44f?style=flat-square">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-blue?style=flat-square">
</p>

<p align="center"><img src="https://count.getloli.com/@Lwogifmanagerreadnums?theme=moebooru" alt="ReadNums"></p>

GIFManager keeps the pictures you send a hundred times a day (reaction GIFs, stickers, plain
emoji, the odd one-line snippet) in a library on your own disk. Press the global hotkey, click a
card, and it is on the clipboard of whatever you were typing into; on Windows it can send the
paste for you and leave the focus where it was.

There is no account. The library is a SQLite database beside your files, and sending makes no
network request.

2.0 rebuilt the interface on Qt Quick: the window, the cards, the settings and the menus are one
design now, and a 1.x library is imported on first start, old settings included — see
[Upgrading and updating](#upgrading-and-updating).

![The library window](assets/screenshot.png)

## What it does

**A library you arrange.** Image groups hold pictures, text groups hold snippets, and a group tag
can be dragged to a new place in the bar. Import files or whole folders, recursively — from the
dialog, or by dropping them on the window. Anything that is not a GIF is converted on the way in:
Pillow keeps every frame of animated PNG/WebP, MJPEG sequences are split and reassembled, and
oversized pictures are scaled down to what a chat app accepts. ffmpeg is optional and used only for
formats Pillow cannot decode; video files are not imported. On Windows the import dialog also lists
the personal emoji of every QQ account it finds, so a whole account comes in with one click.

**Search, sort, tidy.** Search filters the open group as you type and highlights the match, in text
stickers and on image name strips. Sorting runs by import time, name, or how often you actually
send a sticker; that last one is counted, not guessed. Maintenance lives in the same window:
*convert library to GIF* re-encodes legacy PNG/JPEG/WebP stickers and shrinks oversized GIFs, group
by group, with progress and cancel — it replaces the original files, which cannot be undone;
*rearrange* reflows the current group into evenly filled columns, and the same menu sorts it by
name, time or frequency. Deleting a picture that lives in several groups, in the All view where
those duplicates collapse into one card, asks which groups should lose their copy.

**Sending that stays on the keyboard.** The hotkey takes a lone key (`F10`) or a combination
(`Ctrl+Alt+F8`). A bare key is allowed on purpose: a tray utility whose only shortcut demands a
modifier is harder to use, not safer. A click fills the clipboard with the image itself, its file
path, or its text, whichever the sticker is and whichever mode you chose; when it is an image, the
clipboard carries the raw `image/gif`, a first-frame bitmap and the URL together, so QQ and WeChat
paste it as a picture, and an oversized GIF is shrunk to a temporary copy first. Turn on
auto-paste and the paste keystroke goes back to the window you came from; it refuses to type into
a password box it can identify.

**Tray, hotkey, second launch.** The tray icon shows and hides the window, opens settings, starts
an update check, runs the library conversion and quits. Closing the window hides it there with a
bubble, so the program can never become an unreachable process; on a desktop without a tray,
closing really quits. Launching it again never starts a second copy on Windows or Linux: Windows
passes `--toggle`, `--show`, `--hide` or `--quit` to the running copy through a small file
mailbox, Linux through a UNIX socket — the same socket a compositor key binding talks to.

**Editing a whole library at once.** Edit mode turns the grid into a selection surface: click to
toggle a card, drag to paint over several, select all or none, then delete or move the lot
together, with a count in the confirmation. Outside edit mode a card can be dragged into a new
order; the band under the cursor decides whether that is an insert between two cards or a swap
with one, and a guide line shows which before you let go. Holding `Ctrl` while dragging a card out
of the window turns it into a native file drag, ready to drop on the desktop or into a chat.
Text groups are their own multi-column waterfall, where `Ctrl+V` turns every clipboard line into
one text sticker and the editor accepts more than one line.

**Quiet by default.** Dark and light themes apply the moment you pick one, and so do the language
and the global hotkey. HarmonyOS Sans SC ships with the app in six weights, so the grid and its
dialogs measure the same on every machine, whatever fonts the host has installed. The palette stays
low contrast: base surfaces sit a few percent apart and the selected card is the only loud thing in
the window, because a window you open dozens of times a day has no business shouting. Frameless,
remembers the last group and the window geometry, can stay on top, can start with the system.
Settings is one window with six tabs: General, Send, Hotkey, Text, Performance and About. About
carries the version and platform, the author, the repository, the licence and the two maintenance
buttons (check for updates, clear logs); the shortcut list sits at the foot of the Hotkey tab.

**Fast past a thousand stickers.** Frames decode on a worker pool, never on the thread that draws,
and are cached under a pixel budget; only the animations on screen play. The decode queue is
newest-first and drops requests you already scrolled past, so a fast flick through a big group
does not leave the visible row waiting. `Ctrl+wheel` resizes the cards in the window, and
`Alt+wheel` does the same over other Windows applications. The wheel scrolls with easing and
adjustable sensitivity.

## Platforms

| | Windows | Linux | macOS |
|---|---|---|---|
| Interface (Qt Quick) | ✅ | ✅ Wayland verified | ⚠️ untested |
| Frameless window, rounded corners | ✅ DWM | ✅ | ⚠️ untested |
| Global hotkey | ✅ `RegisterHotKey` | ⚠️ Wayland: bind a key to `--toggle` · X11 grab unverified | ❌ not implemented |
| Clipboard: image, path, text | ✅ | ✅ | ⚠️ untested |
| Auto-paste | ✅ `SendInput`, skips password boxes | ⚠️ X11 needs `xdotool` · Wayland forbids it | ⚠️ untested |
| Tray icon | ✅ | ✅ needs a StatusNotifier host | ⚠️ untested |
| Start with the system | ✅ registry | ✅ XDG autostart | ⚠️ untested |
| Second launch blocked / commands forwarded | ✅ mutex + mailbox | ✅ UNIX socket | ❌ a second copy starts |
| QQ one-click import | ✅ NT QQ layout | ❌ | ❌ |
| Per-app GPU preference | ✅ Windows graphics settings | ❌ | ❌ |

The shipped build has been run on Windows and on Arch + niri (Wayland). Two things bite on
Wayland. Global shortcuts belong to the compositor, so the application cannot register one: bind
a key to `gifmanager --toggle`, and `packaging/niri-binds.kdl` has a working example. That
binding is what the second-launch command channel exists for, and why the channel is Linux
native. The other trap is the desktop entry: it has to be installed as `gifmanager.desktop`,
because the XDG portal looks the application up by that name before it hands out an app id —
`scripts/install-desktop-entry.sh` does it.

The X11 code path is written, but the grab has not been exercised on a real X11 session, and the
Linux checks that did run were against the source tree — the `.deb`, AppImage, `.bin` and Arch
packages have not been started on a distribution yet. On Wayland, clipboard copy was verified for
file paths and text; the image mode has not been tried there.

The macOS backend exists and compiles, and its native-library build paths are in place, but
nothing has been executed on a Mac — not by CI, not by hand. Treat the first run as a test.

## Install

Releases are built by hand from `.github/workflows/build.yml` and attached to the release page.

| Platform | File | How |
|---|---|---|
| Windows | `GIFManager-Setup-<version>.exe` | Inno Setup installer, per-user by default |
| Windows | `GIFManager-<version>-win64.zip` | Portable: unpack and run, data stays beside the executable |
| Debian/Ubuntu | `gifmanager_<version>_amd64.deb` | `sudo apt install ./gifmanager_*.deb` |
| Any Linux | `GIFManager-<version>-linux-x86_64.AppImage` | `chmod +x`, then run |
| Any Linux | `GIFManager-<version>-linux-x86_64.bin` | Self-extracting installer, `--help` for options |
| Arch | `gifmanager-<version>-1-x86_64.pkg.tar.zst` | `sudo pacman -U` |

Windows is 64-bit only; the bundled Qt libraries are x86-64. The releases carry everything the
program needs: Qt, the fonts, the icons, the translations and the Rust image pipeline.

From source it is a venv, one requirements file and an entry point:

```bash
git clone https://github.com/LwoSnow/GIFManager.git
cd GIFManager

python -m venv .venv
# Windows: py -3.12 -m venv .venv   (3.12, not whatever `python` is)
source .venv/bin/activate           # Windows: .venv\Scripts\activate

pip install -r requirements.txt
pip install -e .                    # optional: installs gifmanager / gifmanager-qml
python -m gifmanager
```

Use 3.12 for the virtual environment even though the package needs only 3.10: Pillow's pinned
wheel is built for 3.12 specifically, and a 3.14 interpreter from `PATH` fails with an `_imaging`
import error that never mentions the version. `make env` checks this first and tells you the fix.
`python -m gifmanager` starts the interface from the checkout; the `gifmanager` and
`gifmanager-qml` commands come from the editable install.

A fresh source checkout has no prebuilt native decoder: `make native` (or
`scripts/build-native.ps1` on Windows, `scripts/build-native.sh` elsewhere) builds the Rust
pipeline, and `--install` puts it into `resources/` so the app finds it. Without one, GIF cards
stay on their first frame. Release builds already include it.

## Where your data lives

`emoji.db`, the `emojis/<group>/` files and `settings.json` sit together in one directory. Which
directory depends on how you started the program:

| How you run it | Windows | Linux | macOS |
|---|---|---|---|
| From source | `%APPDATA%\GIFManager` | `~/.local/share/GIFManager` | `~/Library/Application Support/GIFManager` |
| Packaged build | `data\` beside the executable | `data/` beside the executable | `data/` beside the executable |

A packaged build keeps the library next to its executable, and falls back to the per-user
directory from the first row of that table when that place is read-only (an AppImage mount, a
system-wide install). The Windows installer defaults to `%LOCALAPPDATA%\Programs\GIFManager`, so its
library lands in `…\GIFManager\data`. Logs never move: `%LOCALAPPDATA%\GIFManager\logs` on Windows,
`~/.cache/GIFManager/logs` on Linux, `~/Library/Logs/GIFManager` on macOS.

`GIFMANAGER_DATA_DIR` overrides the library directory and leaves the logs where they are, which is
how you keep two profiles apart or run from a USB stick. A library in the per-user directory
survives uninstalling; one in the install folder goes when you delete the folder.

## Upgrading and updating

**The old library is adopted on first start.** 1.x wrote its database to `data\` in the program
folder (portable) or `Documents/GIFManager` (installed); a source run wrote it to its own `data\`
folder. This release looks in those places and links the images into the new data directory while
copying the database. Nothing is moved and the old folder keeps working; a progress window you can
cancel covers the copy, and under 200 files the window is skipped.

**If the data directory already has a database**, the old library is offered as a one-time *merge*
instead of being adopted. Either way the answer is remembered per folder, so the question does not
come back.

**Old settings are converted with it.** 1.x stored preferences in the Windows registry; this
release reads them once, when no `settings.json` exists yet, and writes them into the new file:
theme, language, send mode, card scale, hover zoom and the hotkey included. Everything else starts
at its default. On Linux there was no registry to inherit from.

**Doing it by hand** is supported: copy `emoji.db` and the `emojis/` folder into the new data
directory, or point `GIFMANAGER_DATA_DIR` at the old one, and the library opens as it was.

**Updates.** "Check for updates" is in the tray menu and on the About tab, and the automatic check
can be switched off. A manifest signed with Ed25519 is verified against the public key shipped
inside the app; when a manifest carries no signature only its checksum is checked, and the dialog
says which of the two happened. If the project's manifest is unreachable the check falls back to
the GitHub Releases API.

## Building the installers

```bash
make build-qml      # PyInstaller onedir bundle in dist/GIFManager
```

`make build` is an alias: the QML bundle is the only front-end, and the retired Qt Widgets shell
is gone. The release workflow runs only when you trigger it — an installer on every push is noise,
and one run costs the better part of an hour. It builds the Rust pipeline for each platform,
bundles it, reads the version from `gifmanager/__init__.py` so an artifact can never carry a
number the code does not, and wraps one bundle per platform into the formats above. Ticking
`create_release` publishes a draft release with all of them.

Pushing this working directory is not the same as publishing it: it holds two virtual environments,
the Rust build tree and a few stray test files, about 1.9 GB of things nobody needs.
`make-archive.bat` builds a clean zip with `git archive` from tracked files and drops the things
that do not belong in an upload. Upload the contents of the zip, not this folder.

## Working on it

```bash
make check      # environment, layering, style, translations, batch files, Makefile, unit tests
make smoke      # the offscreen smoke suite; needs Qt installed
make run-qml    # run the interface from source
```

Pass your interpreter explicitly if the venv is not active: `make check PYTHON=.venv/Scripts/python.exe`
on Windows, `PYTHON=.venv/bin/python` elsewhere. `make` is GNU Make; on Windows it needs MSYS2 or
Git Bash, because the recipes use POSIX shell syntax (`QT_QPA_PLATFORM=offscreen python …`) that
`cmd.exe` cannot run. `check` runs the other checks in sequence, and `smoke` runs its scripts in
sequence.

`make check` is not decoration, and every check refuses one specific class of mistake:

| Check | It refuses |
|---|---|
| `tools/check_environment.py` | a Pillow that cannot import; warns when the interpreter is not the 3.12 the wheels were verified on |
| `tools/check_layers.py` | a `core` module importing Qt, or front-end logic leaking downwards |
| `tools/check_style.py` | lines over 100 columns, tabs, trailing whitespace, a comment block with no Chinese in it |
| `tools/sync_language_keys.py` | a translation table missing a key another table has |
| `tools/check_batch_encoding.py` | a `.bat` that is not ASCII with CRLF endings |
| `tools/check_makefile.py` | a recipe line indented with spaces, which makes every target unusable |
| `make test` | a broken import or a lost row; 154 unit and integration tests, Qt offscreen |

CI runs the layering, style, translation and unit checks plus the QML smoke test before anything
is packaged. `make smoke` is longer: 17 scripts covering the launcher, the settings window, the
library model, imports, playback, single-instance, Wayland protocol logic and the UI tokens.
`make probe-services` is separate because it needs a real desktop: the offscreen platform has no
tray and no hotkey to register.

`docs/` holds the longer pieces: the layering and how the QML front-end is put together
(`ARCHITECTURE.md`, `QML_FRONTEND.md`), platform setup and troubleshooting (`RUNNING.md`), and the
Linux report (`LINUX_STATUS.md`). `CONTRIBUTING.md` has the comment, commit and pull-request
conventions.

The interface speaks English and Simplified Chinese, switched at runtime under *Settings →
General → Language*. Translations are plain tables in `resources/language/` (399 keys each); to add
one, copy `en_US.json` to `<locale>.json`, translate the values and never the keys, then run
`python tools/sync_language_keys.py`. The file name is the locale the settings page offers, and
the table names itself, so a new file is selectable immediately.

## License and credits

**MIT** — see [LICENSE](LICENSE). Use it, fork it, ship it.

HarmonyOS Sans SC ships in `resources/fonts/` in six weights, redistributed under its own font
licence; the licence text is not bundled, so add it before republishing the fonts in a fork. The
component set follows the ideas in [SWB-QML-UI](https://github.com/xxmzwf/SWB-QML-UI) (MIT) and
shadcn's look, ported to QML rather than linked, because PySide6 ships no Qt CMake package. The
interaction details — press feedback, interruptible motion, contrast as state, optical type —
come from Apple's *Designing Fluid Interfaces* and Emil Kowalski's writing on interface polish.

## Contributors

<p align="left">
  <a href="https://github.com/LwoSnow" title="LwoSnow">
    <img src="https://github.com/LwoSnow.png" alt="LwoSnow" width="48" height="48" style="border-radius:50%" />
  </a>
  <a href="https://github.com/Sunroin9" title="Sunroin9">
    <img src="https://github.com/Sunroin9.png" alt="Sunroin9" width="48" height="48" style="border-radius:50%" />
  </a>
</p>

**LwoSnow** · **Sunroin9**
