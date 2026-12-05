"""Windows backend: registry, Win32 window/input APIs and DWM chrome.

Everything Windows-specific that used to be scattered across `main.py`,
`main_window.py`, `hotkey_manager.py`, `input_sender.py`, `gpu_pref.py` and
`frameless_dialog.py` now lives behind this one module. It registers itself with
`gifmanager.platform.base.Platform` at import time, so no caller has to test
`sys.platform`.

Windows 后端：注册表、Win32 窗口/输入接口与 DWM 外观。

此前散落在 `main.py`、`main_window.py`、`hotkey_manager.py`、`input_sender.py`、
`gpu_pref.py` 与 `frameless_dialog.py` 中的 Windows 专有代码，现在全部位于这一个
模块之后。它在导入时向 `gifmanager.platform.base.Platform` 注册自己，因此没有
调用方需要判断 `sys.platform`。
"""
import logging
import os
import re
import sys
import tempfile
import threading
import time

from gifmanager.core import gpu as gpu_policy
from gifmanager.core import hotkeys as hotkey_core
from gifmanager.platform import base, paths as generic_paths, process

log = logging.getLogger("GIFManager")

IS_WINDOWS = os.name == "nt"


# ===========================================================================
# Paths / 路径
# ===========================================================================

def user_data_dir():
    # %APPDATA%\GIFManager — roaming, because the settings and the emoji
    # database are user data that should follow a roaming profile.
    # %APPDATA%\GIFManager——漫游目录，因为设置与表情数据库属于应随漫游配置文件
    # 迁移的用户数据。
    root = os.environ.get("APPDATA") or os.path.join(
        generic_paths.home_dir(), "AppData", "Roaming")
    return os.path.join(root, generic_paths.APP_DIR_NAME)


def user_config_dir():
    return user_data_dir()


def user_cache_dir():
    # %LOCALAPPDATA% is machine-local and always writable, which is exactly what
    # a cache needs; the previous code used it as the frozen log location.
    # %LOCALAPPDATA% 是本机目录且始终可写，正是缓存需要的；此前的代码把它作为
    # 打包版的日志位置。
    root = os.environ.get("LOCALAPPDATA") or os.path.join(
        generic_paths.home_dir(), "AppData", "Local")
    return os.path.join(root, generic_paths.APP_DIR_NAME)


def user_log_dir():
    return os.path.join(user_cache_dir(), "logs")


def user_documents_dir():
    profile = os.environ.get("USERPROFILE") or generic_paths.home_dir()
    return os.path.join(profile, "Documents")


def resolved_documents_dir():
    # The user's Documents folder, honouring a Known Folder redirection.
    #
    # OneDrive moves Documents to `<OneDrive>\Documents` and rewrites the
    # `User Shell Folders\Personal` value. The previous release used
    # `QStandardPaths.DocumentsLocation`, which follows that redirection; a scan that
    # only looked at `%USERPROFILE%\Documents` would silently find nothing for any
    # user with OneDrive enabled.
    # 用户的"文档"目录，遵循已知文件夹重定向。
    #
    # OneDrive 会把"文档"移到 `<OneDrive>\Documents` 并改写
    # `User Shell Folders\Personal` 值。上一版本用 `QStandardPaths.DocumentsLocation`，
    # 它会跟随该重定向；只看 `%USERPROFILE%\Documents` 的扫描会在任何开启 OneDrive 的
    # 用户那里静默找不到东西。
    if _winreg is not None:
        try:
            key = _winreg.OpenKey(
                _winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                r"\User Shell Folders")
            try:
                value, _kind = _winreg.QueryValueEx(key, "Personal")
            finally:
                _winreg.CloseKey(key)
            expanded = os.path.expandvars(str(value or ""))
            if expanded and os.path.isdir(expanded):
                return expanded
        except OSError:
            pass
    return user_documents_dir()


def qq_emoji_accounts(documents=None):
    # QQ accounts whose personal emoji folder exists, with an importable-image count.
    #
    # 1.0.6's "import from QQ" scan, kept as data rather than a menu callback so a
    # test can point it at a synthetic Tencent Files tree. Only the NT QQ layout is
    # supported (`<qq>/nt_qq/nt_data/Emoji/personal_emoji/Ori`), which is what the
    # original supported; account folders are the pure-digit ones.
    #
    # Returns [{qq, path, count}], sorted by account number.
    # 存在个人表情目录的 QQ 账号，以及可导入图片数。
    #
    # 1.0.6 的"从 QQ 导入"扫描，作为"数据"而非菜单回调保留，使测试可以把它指向合成的
    # Tencent Files 目录。只支持 NT QQ 布局
    #（`<qq>/nt_qq/nt_data/Emoji/personal_emoji/Ori`），与原版一致；账号目录是纯数字
    # 的那些。
    #
    # 返回按账号排序的 [{qq, path, count}]。
    from gifmanager.core.imaging import signatures

    base = os.path.join(documents or resolved_documents_dir(), "Tencent Files")
    accounts = []
    try:
        entries = list(os.scandir(base))
    except OSError:
        return accounts
    for entry in entries:
        try:
            if not entry.is_dir() or not entry.name.isdigit():
                continue
        except OSError:
            continue
        folder = os.path.join(entry.path, "nt_qq", "nt_data", "Emoji",
                              "personal_emoji", "Ori")
        if not os.path.isdir(folder):
            continue
        count = 0
        try:
            for item in os.scandir(folder):
                try:
                    if item.is_file() and signatures.is_importable(item.path):
                        count += 1
                except OSError:
                    continue
        except OSError:
            continue
        if count:
            accounts.append({"qq": entry.name, "path": folder, "count": count})
    accounts.sort(key=lambda account: account["qq"])
    return accounts


# ===========================================================================
# Win32 primitives / Win32 原语
# ===========================================================================

_winreg = None
if IS_WINDOWS:
    try:
        import winreg as _winreg
    except ImportError:
        _winreg = None

_user32 = None
_kernel32 = None
_dwmapi = None
_ctypes = None
_wintypes = None

if IS_WINDOWS:
    import ctypes as _ctypes
    import ctypes.wintypes as _wintypes

    _user32 = _ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = _ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        _dwmapi = _ctypes.WinDLL("dwmapi", use_last_error=True)
    except OSError:
        _dwmapi = None

# Window handle functions must declare argtypes/restype, otherwise ctypes
# converts handles through c_int (32-bit), truncating 64-bit handles above
# 2^31 and making handle comparisons (foreground == manager) fail.
# 窗口句柄函数必须声明 argtypes/restype，否则 ctypes 按 c_int（32 位）转换句柄，
# 64 位句柄超过 2^31 会被截断，导致句柄比较（前台 == 管理器）失配。
if _user32 is not None:
    _user32.GetForegroundWindow.restype = _wintypes.HWND
    # `CallNextHookEx` must be typed for the same reason the handle functions are:
    # without argtypes, ctypes converts LPARAM through C `int` (32 bits), and a
    # mouse-hook LPARAM is a full pointer-width value. On a 64-bit desktop that
    # raised `OverflowError: int too long to convert` inside the hook callback on
    # EVERY mouse event, and the hook then returned nothing instead of chaining -
    # measured while testing the global Alt+wheel feature.
    # `CallNextHookEx` 必须像句柄函数一样声明类型：没有 argtypes 时 ctypes 按 C 的
    # `int`（32 位）转换 LPARAM，而鼠标钩子的 LPARAM 是完整的指针宽度。在 64 位桌面上，
    # 这会在"每一次"鼠标事件的钩子回调里抛 `OverflowError: int too long to convert`，
    # 钩子随后返回空值而不是继续传递链——这是测试全局 Alt+滚轮时实测到的。
    _user32.CallNextHookEx.argtypes = (
        _wintypes.HHOOK, _ctypes.c_int, _wintypes.WPARAM, _wintypes.LPARAM)
    _user32.CallNextHookEx.restype = _ctypes.c_ssize_t
    # The hook handle is a pointer-width HHOOK. Without a restype it comes back as
    # C `int`, so `CallNextHookEx` would be chaining with a truncated handle.
    # 钩子句柄是指针宽度的 HHOOK。缺 restype 时它以 C 的 `int` 返回，于是
    # `CallNextHookEx` 会用被截断的句柄继续传递事件链。
    _user32.SetWindowsHookExW.restype = _wintypes.HHOOK
    _user32.UnhookWindowsHookEx.argtypes = (_wintypes.HHOOK,)
    _user32.UnhookWindowsHookEx.restype = _wintypes.BOOL
    for _name, _args in (
        ("SetForegroundWindow", (_wintypes.HWND,)),
        ("BringWindowToTop", (_wintypes.HWND,)),
        ("IsWindow", (_wintypes.HWND,)),
        ("ShowWindow", (_wintypes.HWND, _ctypes.c_int)),
    ):
        _getattr = getattr(_user32, _name)
        _getattr.argtypes = _args
        _getattr.restype = _wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = (
        _wintypes.HWND, _ctypes.POINTER(_wintypes.DWORD))
    _user32.GetWindowThreadProcessId.restype = _wintypes.DWORD
    _user32.AttachThreadInput.argtypes = (
        _wintypes.DWORD, _wintypes.DWORD, _wintypes.BOOL)
    _user32.AttachThreadInput.restype = _wintypes.BOOL
    _user32.GetClassNameW.argtypes = (
        _wintypes.HWND, _wintypes.LPWSTR, _ctypes.c_int)
    _user32.GetClassNameW.restype = _ctypes.c_int
    _user32.SendMessageW.argtypes = (
        _wintypes.HWND, _wintypes.UINT, _wintypes.WPARAM, _wintypes.LPARAM)
    _user32.SendMessageW.restype = _ctypes.c_ssize_t
    _user32.EnumChildWindows.argtypes = (
        _wintypes.HWND,
        _ctypes.WINFUNCTYPE(_ctypes.c_bool, _wintypes.HWND, _wintypes.LPARAM),
        _wintypes.LPARAM)
    _user32.EnumChildWindows.restype = _wintypes.BOOL
    _user32.GetGUIThreadInfo.argtypes = (_wintypes.DWORD, _ctypes.c_void_p)
    _user32.GetGUIThreadInfo.restype = _wintypes.BOOL
    # Window-style and placement calls take/return pointer-width values. Without
    # argtypes ctypes converts the HWND through C `int` (32 bits), so on a 64-bit
    # process a handle above 2 GB is truncated and the call targets the wrong
    # window; `GetWindowLongW` also returns a truncated LONG_PTR without restype.
    # 窗口样式/位置调用接收并返回指针宽度的值。没有 argtypes 时 ctypes 会按 C 的 `int`
    #（32 位）转换 HWND，64 位进程中高于 2 GB 的句柄被截断、调用落到错误的窗口；
    # `GetWindowLongW` 缺少 restype 时同样返回被截断的 LONG_PTR。
    _user32.GetWindowLongW.argtypes = (_wintypes.HWND, _ctypes.c_int)
    _user32.GetWindowLongW.restype = _ctypes.c_ssize_t
    _user32.SetWindowLongW.argtypes = (_wintypes.HWND, _ctypes.c_int,
                                       _ctypes.c_ssize_t)
    _user32.SetWindowLongW.restype = _ctypes.c_ssize_t
    _user32.SetWindowPos.argtypes = (
        _wintypes.HWND, _wintypes.HWND, _ctypes.c_int, _ctypes.c_int,
        _ctypes.c_int, _ctypes.c_int, _wintypes.UINT)
    _user32.SetWindowPos.restype = _wintypes.BOOL
    _kernel32.CreateMutexW.argtypes = (
        _ctypes.c_void_p, _wintypes.BOOL, _wintypes.LPCWSTR)
    _kernel32.CreateMutexW.restype = _wintypes.HANDLE


# ===========================================================================
# Single instance / 单实例
# ===========================================================================

class WindowsInstanceHandle:
    # The single-instance handle: the mutex plus the command mailbox.
    #
    # The mailbox exists because a second launch must be able to tell the running
    # instance "toggle" / "show" / "hide" / "quit". On Windows the mutex alone can only
    # say "already running", so `--toggle` from a shell shortcut used to print a
    # message and exit without doing anything. A directory of one-shot files is the
    # transport: each command is a separate file, so a writer never has to lock and a
    # reader never truncates a file another process is writing. The front-end polls
    # `drain()` (see `_start_command_poller`), so nothing here needs a window handle or
    # a message loop.
    # 单实例句柄：互斥量加命令邮箱。
    #
    # 邮箱存在的原因：第二次启动必须能告诉运行中的实例 "toggle"/"show"/"hide"/"quit"。
    # 在 Windows 上，互斥量只能说明"已在运行"，因此从快捷方式传来的 `--toggle` 过去只会
    # 打一条消息然后退出，什么也不做。传输方式是"一次性文件目录"：每条命令一个独立文件，
    # 因此写者无需加锁，读者也不会截断另一个进程正在写的文件。前端轮询 `drain()`（见
    # `_start_command_poller`），所以这里既不需要窗口句柄也不需要消息循环。

    def __init__(self, mutex_handle, command_dir):
        self.mutex_handle = mutex_handle
        self.command_dir = command_dir

    def close(self):
        # Close the mutex WITHOUT the bookkeeping `release()` performs - the equivalent of the
        # process
        # dying, which is what frees the name for the next launch. Deliberately not called
        # `release`: a
        # caller that mixes the two up would leave `_handles` pointing at a dead mutex.
        # 关闭互斥量，但不做 `release()` 的簿记——这等价于进程死亡，而正是它把名字腾给下一次启动。刻意
        # 不叫 `release`：把它与后者弄混的调用方会让 `_handles` 指向一个已死的互斥量。
        handle = self.mutex_handle
        self.mutex_handle = None
        if not handle:
            return False
        try:
            _kernel32.CloseHandle(handle)
        except Exception:
            log.exception("single-instance: closing the mutex handle failed")
            return False
        return True

    def drain(self):
        # Return the pending commands in arrival order, deleting each file.
        #
        # Unknown content is dropped rather than returned. `notify` refuses it, but a file can
        # also be
        # written straight into the mailbox; the reader is the last place able to refuse to act
        # on it.
        # 按到达顺序返回待处理命令，并删除对应文件。
        #
        # 未知内容被丢弃而不是返回。`notify` 会拒绝它，但文件也能被直接写进邮箱；读取方是最后一个能够
        # 拒绝执行它的地方。
        commands = []
        try:
            names = sorted(os.listdir(self.command_dir))
        except OSError:
            return commands
        for name in names:
            if not name.endswith(".cmd"):
                continue
            path = os.path.join(self.command_dir, name)
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    command = handle.read().strip()
            except OSError:
                continue
            try:
                os.remove(path)
            except OSError:
                # Another reader (or the OS) already removed it; the command was
                # still read, so it is delivered exactly once.
                # 另一个读者（或系统）已经删掉了它；命令仍被读到，因此恰好投递一次。
                pass
            if not command:
                continue
            if command not in base.SINGLE_INSTANCE_COMMANDS:
                log.warning("single-instance: dropping unknown command %r", command)
                continue
            commands.append(command)
        return commands


class WindowsSingleInstance(base.SingleInstanceBackend):
    # Named-mutex single-instance guard, with a file mailbox for commands.
    #
    # The mutex name is independent of the .py/.exe file name and does not rely
    # on PIDs, so it keeps working after packaging into an exe and across
    # different launch paths.
    # 命名互斥量的单实例守卫，外加用于命令的文件邮箱。
    #
    # 互斥名与 .py/.exe 文件名无关、不依赖 PID，因此打包成 exe 后依然有效，不同的
    # 启动路径也能互相识别。
    name = "windows-mutex"
    available = IS_WINDOWS

    # ERROR_ALREADY_EXISTS / 已存在
    ERROR_ALREADY_EXISTS = 183

    def __init__(self):
        self._handles = {}

    @staticmethod
    def command_dir(name):
        # One directory per application name, under the per-user temp directory.
        # The name is sanitised because it becomes a path component.
        # 每个应用名一个目录，位于按用户临时目录下。名称会做净化，因为它会成为路径
        # 的一部分。
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_"
                       for ch in str(name or "gifmanager"))
        return os.path.join(tempfile.gettempdir(),
                            f"gifmanager-commands-{safe}")

    def acquire(self, name):
        if not IS_WINDOWS:
            return True, None
        mutex_name = f"Local\\{name}_SingleInstance"
        handle = _kernel32.CreateMutexW(None, False, mutex_name)
        already = _kernel32.GetLastError() == self.ERROR_ALREADY_EXISTS
        if already:
            _kernel32.CloseHandle(handle)
            return False, None
        # A fresh owner starts with an empty mailbox: a command written while no
        # instance was listening must not fire the moment this one opens.
        # 新的持有者从空邮箱开始：在没有实例监听时写入的命令，不得在这个实例刚打开时
        # 就被执行。
        directory = self.command_dir(name)
        try:
            os.makedirs(directory, exist_ok=True)
            for entry in os.listdir(directory):
                if entry.endswith(".cmd"):
                    os.remove(os.path.join(directory, entry))
        except OSError:
            log.exception("single-instance: cannot clear %s", directory)
        instance = WindowsInstanceHandle(handle, directory)
        self._handles[mutex_name] = instance
        return True, instance

    def release(self, handle):
        if handle is None:
            return True
        mutex = getattr(handle, "mutex_handle", handle)
        try:
            _kernel32.CloseHandle(mutex)
        except Exception:
            return False
        directory = getattr(handle, "command_dir", "")
        if directory:
            try:
                for entry in os.listdir(directory):
                    os.remove(os.path.join(directory, entry))
            except OSError:
                pass
        for key, value in list(self._handles.items()):
            if value is handle or getattr(value, "mutex_handle", None) == mutex:
                del self._handles[key]
        return True

    def notify(self, name, message):
        # Deliver one command to the running owner. True when it was written.
        #
        # The filename carries a monotonic-ish timestamp and the pid, so two quick
        # launches cannot collide and `drain()` can order them.
        # 向正在运行的持有者投递一条命令。写入成功时为 True。
        #
        # 文件名携带时间戳与 pid，因此两次快速启动不会互相覆盖，而 `drain()` 也能排序。
        if not IS_WINDOWS:
            return False
        # A CLOSED vocabulary, enforced on the WRITING side: the mailbox is a directory in the
        # per-user temp
        # folder, so refusing here is what keeps an arbitrary string from ever becoming a
        # command the running
        # instance will act on.
        # "封闭"词汇表，在"写入"侧强制：邮箱是用户临时目录里的一个目录，因此在写入处拒绝，才能保证任意
        # 字符串永远不会变成运行中实例会执行的命令。
        command = str(message or "").strip()
        if command not in base.SINGLE_INSTANCE_COMMANDS:
            log.warning("single-instance: refusing unknown command %r", command)
            return False
        directory = self.command_dir(name)
        try:
            os.makedirs(directory, exist_ok=True)
            stamp = f"{time.time_ns():020d}-{os.getpid():08d}"
            path = os.path.join(directory, f"{stamp}.cmd")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(command)
            return True
        except OSError:
            log.exception("single-instance: cannot deliver %r", message)
            return False


# ===========================================================================
# Window chrome / 窗口外观
# ===========================================================================

class WindowsWindow(base.WindowBackend):
    # DWM corner preference and taskbar visibility.
    # DWM 圆角首选项与任务栏可见性。
    name = "windows-dwm"
    available = IS_WINDOWS

    # DWMWA_WINDOW_CORNER_PREFERENCE / 圆角首选项属性
    DWMWA_WINDOW_CORNER_PREFERENCE = 33
    # DWMWCP_ROUND / 圆角
    DWMWCP_ROUND = 2
    # DWMWA_SYSTEMBACKDROP_TYPE / 系统背景材质属性
    DWMWA_SYSTEMBACKDROP_TYPE = 38
    # DWMWA_USE_IMMERSIVE_DARK_MODE / 沉浸式深色模式属性
    DWMWA_USE_IMMERSIVE_DARK_MODE = 20

    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_APPWINDOW = 0x00040000
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_NOZORDER = 0x0004
    SWP_FRAMECHANGED = 0x0020

    def _set_attribute(self, hwnd, attribute, value):
        if not IS_WINDOWS or _dwmapi is None or not hwnd:
            return False
        try:
            _dwmapi.DwmSetWindowAttribute(
                int(hwnd), attribute,
                _ctypes.byref(_ctypes.c_int(value)),
                _ctypes.sizeof(_ctypes.c_int))
            return True
        except Exception:
            # Windows 10 and earlier do not implement these attributes; the
            # square corners are simply kept.
            # Windows 10 及更早版本不实现这些属性；保持直角即可。
            return False

    def apply_rounded_corners(self, hwnd):
        return self._set_attribute(
            hwnd, self.DWMWA_WINDOW_CORNER_PREFERENCE, self.DWMWCP_ROUND)

    def apply_backdrop(self, hwnd, material):
        # 2 = Mica, 3 = Acrylic (Windows 11 22H2+). Unknown names are ignored.
        # 2 = 云母，3 = 亚克力（Windows 11 22H2+）。未知名称忽略。
        kinds = {"mica": 2, "acrylic": 3, "tabbed": 4}
        kind = kinds.get(str(material).lower())
        if kind is None:
            return False
        return self._set_attribute(
            hwnd, self.DWMWA_SYSTEMBACKDROP_TYPE, kind)

    def set_dark_mode(self, hwnd, dark):
        return self._set_attribute(
            hwnd, self.DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if dark else 0)

    def set_skip_taskbar(self, hwnd, skip):
        if not IS_WINDOWS or not hwnd:
            return False
        try:
            style = _user32.GetWindowLongW(int(hwnd), self.GWL_EXSTYLE)
            if skip:
                style = (style | self.WS_EX_TOOLWINDOW) & ~self.WS_EX_APPWINDOW
            else:
                style = (style | self.WS_EX_APPWINDOW) & ~self.WS_EX_TOOLWINDOW
            _user32.SetWindowLongW(int(hwnd), self.GWL_EXSTYLE, style)
            _user32.SetWindowPos(
                int(hwnd), 0, 0, 0, 0, 0,
                self.SWP_NOMOVE | self.SWP_NOSIZE | self.SWP_NOZORDER
                | self.SWP_FRAMECHANGED)
            return True
        except Exception as exc:
            log.warning("set_skip_taskbar: failed for %s -> %s", hwnd, exc)
            return False


# ===========================================================================
# Global hotkeys / 全局热键
# ===========================================================================

# Win32 modifier flags / Win32 修饰键标志
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

# WM_APP-range commands that marshal registration onto the hotkey thread.
# `RegisterHotKey` with a NULL window posts WM_HOTKEY to the REGISTERING
# thread, so every registration/unregistration MUST happen on the same
# dedicated thread that runs the message pump — a registration from any other
# thread would queue WM_HOTKEY where nobody ever reads it.
# WM_APP 区段命令：把注册编组到热键线程。`RegisterHotKey` 在窗口为 NULL 时把
# WM_HOTKEY 投递给"注册线程"，因此一切注册/注销都必须与消息泵同线程——在其他线程
# 注册会让 WM_HOTKEY 排进一个永远无人读取的队列。
WM_APP_REREGISTER = 0x8100
WM_APP_UNREGISTER = 0x8101

# Window messages for the clipboard and focus handling /
# 剪贴板与焦点处理所用的窗口消息
WM_PASTE = 0x0302

# Virtual-key codes for the named keys a global hotkey may use /
# 全局热键可能使用的具名按键的虚拟键码
_VK_NAMED = {
    "SPACE": 0x20, "TAB": 0x09, "ESC": 0x1B, "ENTER": 0x0D,
    "BACKSPACE": 0x08, "DELETE": 0x2E, "INSERT": 0x2D,
    "HOME": 0x24, "END": 0x23, "PAGEUP": 0x21, "PAGEDOWN": 0x22,
    "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27,
    "MINUS": 0xBD, "EQUAL": 0xBB, "COMMA": 0xBC, "PERIOD": 0xBE,
    "SLASH": 0xBF, "SEMICOLON": 0xBA, "QUOTE": 0xDE,
    "BRACKETLEFT": 0xDB, "BRACKETRIGHT": 0xDD, "BACKSLASH": 0xDC,
    "GRAVE": 0xC0,
    # RegisterHotKey takes KEYBOARD virtual keys, so the mouse markers only
    # map to something syntactically valid; a mouse-button hotkey is not
    # reliable on Windows and the UI should say so.
    # RegisterHotKey 取的是"键盘"虚拟键，因此鼠标标记只映射到语法上合法的值；
    # Windows 上鼠标键热键并不可靠，界面应说明这一点。
    "MOUSE4": 0x05, "MOUSE5": 0x06,
}


def key_to_vk(key_name):
    # Portable key name -> Win32 virtual-key code, or None /
    # 可移植按键名 -> Win32 虚拟键码，未知返回 None
    name = hotkey_core.canonical_key(key_name)
    if not name:
        return None
    if len(name) == 1 and name.isalpha():
        return ord(name)
    if len(name) == 1 and name.isdigit():
        return ord(name)
    if name.startswith("F") and name[1:].isdigit():
        number = int(name[1:])
        if 1 <= number <= 24:
            return 0x70 + (number - 1)
    return _VK_NAMED.get(name)


def modifiers_to_win(modifiers):
    flags = 0
    if modifiers & hotkey_core.MOD_CTRL:
        flags |= MOD_CONTROL
    if modifiers & hotkey_core.MOD_ALT:
        flags |= MOD_ALT
    if modifiers & hotkey_core.MOD_SHIFT:
        flags |= MOD_SHIFT
    if modifiers & hotkey_core.MOD_META:
        flags |= MOD_WIN
    return flags


class WindowsHotkeyBackend(base.HotkeyBackend):
    # Registers global hotkeys with `RegisterHotKey` and reports presses
    # through a callback.
    #
    # `RegisterHotKey` posts `WM_HOTKEY` to the CALLING THREAD's message queue,
    # so registration and the message pump must share one dedicated thread.
    # Running that thread here — instead of relying on the host toolkit's native
    # event filter — means the Qt layer needs no Windows-specific code at all,
    # and a message Qt happened to consume can never swallow a hotkey.
    # The callback is therefore invoked on this thread and must marshal to the
    # UI thread itself (the Qt front-end uses a queued signal).
    #
    # 用 `RegisterHotKey` 注册全局热键，并通过回调上报按键。
    #
    # `RegisterHotKey` 把 `WM_HOTKEY` 投递到"调用线程"的消息队列，因此注册与消息
    # 循环必须共用同一个专用线程。把该线程放在这里——而不是依赖宿主工具包的原生
    # 事件过滤器——使 Qt 层完全不需要 Windows 专有代码，且被 Qt 消费掉的消息也
    # 不可能吞掉热键。因此回调在本线程上触发，需自行转投到界面线程（Qt 前端用
    # 队列信号完成）。
    name = "windows-registerhotkey"
    available = IS_WINDOWS

    # Ids: 1 is the live hotkey, 101 a probe used to test a combination without
    # dropping the currently registered one.
    # id：1 为生效热键，101 为探测用，用于在不丢弃当前注册的情况下测试组合键。
    HOTKEY_ID = 1
    PROBE_ID = 101

    def __init__(self):
        self._lock = threading.RLock()
        self._binding = None
        self._callback = None
        self._thread = None
        self._thread_id = None
        self._ready = threading.Event()
        # Completed by the pump thread after a marshalled re-register/unregister,
        # so `register()` can return the real outcome synchronously.
        # 由泵线程在编组后的重注册/注销完成后置位，使 `register()` 能同步拿到真实结果。
        self._register_done = threading.Event()
        self._registered = False

    # ---- thread management / 线程管理 ----------------------------------

    def _ensure_thread(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._message_loop, name="WinHotkeyThread", daemon=True)
            self._thread.start()
        # Wait for the thread to own a message queue before any registration
        # happens on it. The wait MUST happen outside `self._lock`: the pump
        # thread acquires the same lock before it can set `_ready`, so waiting
        # while holding it was a self-deadlock that burned the full timeout on
        # EVERY fresh thread - measured 3.009 s per registration, once at
        # startup and again after every hotkey change (each change stops and
        # restarts this thread). Releasing the lock first lets the pump announce
        # readiness on its first scheduling slot, milliseconds later.
        # 在它上面执行任何注册前，先等该线程拥有消息队列。该等待"必须"在
        # `self._lock` 之外：消息泵线程要先取得同一把锁才能置位 `_ready`，因此持锁等待
        # 是自死锁，会在"每一个"新线程上烧满超时——实测每次注册 3.009 秒，启动时一次，
        # 每次改热键后又一次（每次改动都会停掉再重启该线程）。先释放锁使消息泵能在它的
        # 第一个调度时机宣布就绪，只需毫秒级。
        self._ready.wait(timeout=3.0)

    def _message_loop(self):
        self._thread_id = _kernel32.GetCurrentThreadId()
        # Force the queue into existence so `RegisterHotKey` from this thread
        # works immediately.
        # 强制创建消息队列，使本线程上的 `RegisterHotKey` 立即可用。
        msg = _wintypes.MSG()
        _user32.PeekMessageW(_ctypes.byref(msg), 0, 0, 0, 0)
        # Register the pending binding BEFORE announcing readiness: the caller
        # of `register()` returns the result it finds after `_ready`, and a
        # binding registered by the CALLER's thread would never receive its
        # WM_HOTKEY (this thread owns the pump).
        # 在宣布就绪"之前"注册待注册的绑定：`register()` 的调用方在 `_ready` 之后
        # 读取结果，而由调用方线程完成的注册永远收不到自己的 WM_HOTKEY（消息泵在本
        # 线程）。
        with self._lock:
            if self._binding is not None:
                self._register_locked(self._binding)
        self._ready.set()
        # The startup registration is also an outcome `register()` waits for:
        # thread scheduling can starve it well past `_ready`, and a caller that
        # reads `_registered` before this line would report a live hotkey as
        # refused.
        # 启动注册同样是 `register()` 要等的"结果"：线程调度可能让它远晚于 `_ready`
        # 才运行，而在此行之前读取 `_registered` 的调用方会把活着的热键报成被拒绝。
        self._register_done.set()
        while True:
            result = _user32.GetMessageW(_ctypes.byref(msg), 0, 0, 0)
            if result in (0, -1):  # WM_QUIT or error / 退出或出错
                break
            if msg.message == WM_HOTKEY:
                with self._lock:
                    callback = self._callback
                if callback is not None:
                    try:
                        callback()
                    except Exception:
                        log.exception("hotkey callback failed")
            elif msg.message == WM_APP_REREGISTER:
                with self._lock:
                    if self._binding is not None:
                        self._register_locked(self._binding)
                self._register_done.set()
            elif msg.message == WM_APP_UNREGISTER:
                with self._lock:
                    self._unregister_locked()
                self._register_done.set()
            _user32.TranslateMessage(_ctypes.byref(msg))
            _user32.DispatchMessageW(_ctypes.byref(msg))
        with self._lock:
            self._unregister_locked()
        self._thread_id = None

    def _stop_thread(self):
        with self._lock:
            thread = self._thread
            thread_id = self._thread_id
        if thread is None:
            return
        if thread_id:
            _user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
        thread.join(timeout=2.0)
        with self._lock:
            self._thread = None

    # ---- registration / 注册 -------------------------------------------

    def _vk_and_mods(self, binding):
        vk = key_to_vk(binding.key)
        if vk is None:
            return None, None
        return vk, modifiers_to_win(binding.modifiers) | MOD_NOREPEAT

    def _register_locked(self, binding):
        vk, mods = self._vk_and_mods(binding)
        if vk is None:
            log.warning("hotkey: %r has no Windows key code", binding.key)
            return False
        # Probe first: registering the live id directly would drop a working
        # hotkey when the new combination is already taken by another program.
        # 先探测：直接注册生效 id 会在新组合键已被其他程序占用时丢掉正在工作的热键。
        if not _user32.RegisterHotKey(0, self.PROBE_ID, mods, vk):
            error = _ctypes.get_last_error()
            log.info("hotkey: combination already in use (err=%s)", error)
            return False
        _user32.UnregisterHotKey(0, self.PROBE_ID)
        if self._registered:
            _user32.UnregisterHotKey(0, self.HOTKEY_ID)
            self._registered = False
        if not _user32.RegisterHotKey(0, self.HOTKEY_ID, mods, vk):
            log.warning("hotkey: registration failed for %s", binding.describe())
            return False
        self._registered = True
        return True

    def _unregister_locked(self):
        if self._registered:
            _user32.UnregisterHotKey(0, self.HOTKEY_ID)
            self._registered = False

    def register(self, hotkey_id, binding, callback):
        if not IS_WINDOWS:
            return None
        if not binding.is_set:
            self.unregister_all()
            return None
        with self._lock:
            self._binding = binding
            self._callback = callback
            fresh = self._thread is None
            self._register_done.clear()
        if fresh:
            # A fresh thread registers the binding itself before it reports
            # readiness (see `_message_loop`); the wait below is what makes the
            # OUTCOME (not just the queue) observable.
            # 新线程在报告就绪前自行注册绑定（见 `_message_loop`）；下面的等待让
            # "结果"（而不只是队列）可被观察。
            self._ensure_thread()
        else:
            # The pump already runs: marshal the registration onto it. Doing it
            # on the caller's thread would put WM_HOTKEY in a queue nobody
            # pumps.
            # 泵已在跑：把注册编组过去。在调用方线程注册会让 WM_HOTKEY 排进无人
            # 泵送的队列。
            _user32.PostThreadMessageW(self._thread_id, WM_APP_REREGISTER,
                                       0, 0)
        # Both paths converge here: the pump sets `_register_done` after the
        # registration attempt, so this read sees the final state.
        # 两条路径在此汇合：泵在注册尝试后置位 `_register_done`，因此这次读取看到的
        # 是最终状态。
        self._register_done.wait(timeout=2.0)
        with self._lock:
            return hotkey_id if self._registered else None

    def unregister(self, token):
        with self._lock:
            thread_id = self._thread_id
            self._binding = None
            self._callback = None
            if not self._registered:
                return True
            self._register_done.clear()
        if thread_id:
            # Unregistration must run on the thread that owns the registration.
            # 注销必须在持有注册的线程上执行。
            _user32.PostThreadMessageW(thread_id, WM_APP_UNREGISTER, 0, 0)
            self._register_done.wait(timeout=2.0)
        else:
            with self._lock:
                self._unregister_locked()
        return True

    def unregister_all(self):
        with self._lock:
            self._unregister_locked()
            self._binding = None
            self._callback = None
        self._stop_thread()
        return 1

    @property
    def is_registered(self):
        with self._lock:
            return self._registered

    def shutdown(self):
        return self.unregister_all()


# Constants for the global scroll watcher. The watcher uses RAW INPUT, not a
# low-level mouse hook: see the class comment for why that distinction is the whole
# difference between "works" and "makes the pointer stutter".
# 全局滚动监视所用的常量。它使用"原始输入"而不是低级鼠标钩子：为什么这个区别就是
# "能用"与"让指针卡顿"的全部差别，见类注释。
VK_MENU = 0x12


class WindowsScrollWatcher(base.HotkeyBackend):
    # Reports global Alt+wheel events through RAW INPUT (a message-only window),
    # NOT through a `WH_MOUSE_LL` hook.
    #
    # # Why the hook had to go
    #
    # `WH_MOUSE_LL` runs the callback SYNCHRONOUSLY inside the system's input path:
    # Windows delivers the message to the installing thread and WAITS for it before
    # the mouse event continues to any application. With a Python callback that wait
    # is Python interpreter time - plus the GIL, which the GUI thread holds most of
    # the time - so every single mouse move drags behind the interpreter. The first
    # version also parked its message loop in `time.sleep(50ms)`, which made the
    # worst case a full 50 ms delay per event. On a real desktop this is exactly
    # "the cursor stutters", and it is a property of the mechanism, not of a bug in
    # the callback.
    #
    # Raw input is ASYNCHRONOUS: `WM_INPUT` is posted to a message-only window and
    # the system never waits for the handler, so a slow interpreter can delay the
    # zoom feedback but can never delay the pointer. The Alt key is checked BEFORE
    # parsing the raw packet, so a pointer move costs one `GetAsyncKeyState` and
    # nothing else.
    # 通过"原始输入"（一个仅消息窗口）上报全局 Alt+滚轮，而不是 `WH_MOUSE_LL` 钩子。
    #
    # # 为什么必须去掉钩子
    #
    # `WH_MOUSE_LL` 会在系统的输入路径里"同步"执行回调：Windows 把消息投递给安装线程，
    # 并"等待"它执行完，鼠标事件才会继续送往任何应用。对 Python 回调而言，这段等待就是
    # 解释器时间——再加上 GUI 线程大部分时间持有的 GIL——于是每一次鼠标移动都拖在解释器
    # 后面。第一版还把消息循环停在 `time.sleep(50ms)` 里，使最坏情况变成每个事件整整
    # 50 毫秒延迟。在真实桌面上这正是"指针卡顿"，而它是机制的性质，不是回调里的缺陷。
    #
    # 原始输入是"异步"的：`WM_INPUT` 被投递到仅消息窗口，系统从不等待处理函数，因此
    # 解释器再慢也只能延迟缩放的反馈，永远不能延迟指针。Alt 状态在解析原始数据"之前"
    # 检查，因此一次指针移动只花一次 `GetAsyncKeyState`，别无其它。
    name = "windows-raw-wheel"
    available = IS_WINDOWS

    WM_INPUT = 0x00FF
    WM_QUIT = 0x0012
    RID_INPUT = 0x10000003
    RIDEV_INPUTSINK = 0x00000100
    RIM_TYPEMOUSE = 0
    RI_MOUSE_WHEEL = 0x0400
    RI_MOUSE_HWHEEL = 0x0800
    # (HWND)-3: a message-only window, invisible and never on screen.
    # (HWND)-3：仅消息窗口，不可见、也永不出现在屏幕上。
    HWND_MESSAGE = -3

    def __init__(self):
        self._thread = None
        self._thread_id = None
        self._callback = None
        self._lock = threading.RLock()
        self._running = False
        self._ready = threading.Event()
        # Set only when the message-only window and the raw-input registration both
        # succeeded, so `start()` can return the OUTCOME rather than "a thread exists".
        # 仅在只消息窗口与原始输入注册都成功时置位，使 `start()` 返回"结果"而不是"线程存在"。
        self._started = False
        # Diagnostics: how many mouse packets and wheel packets arrived. A probe can
        # move the pointer / inject a wheel and read these without a hook.
        # 诊断计数：到达了多少鼠标包与滚轮包。探针可以移动指针或注入滚轮并读取它们，
        # 无需钩子。
        self.mouse_events = 0
        self.wheel_events = 0

    # ---- thread body / 线程主体 -----------------------------------------

    def _run(self):
        import ctypes
        from ctypes import wintypes

        user32 = _user32
        kernel32 = _kernel32
        if user32 is None or kernel32 is None:
            self._ready.set()
            return

        wndproc_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", wndproc_type),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        class RAWINPUTDEVICE(ctypes.Structure):
            _fields_ = [
                ("usUsagePage", wintypes.USHORT),
                ("usUsage", wintypes.USHORT),
                ("dwFlags", wintypes.DWORD),
                ("hwndTarget", wintypes.HWND),
            ]

        class RAWINPUTHEADER(ctypes.Structure):
            _fields_ = [
                ("dwType", wintypes.DWORD),
                ("dwSize", wintypes.DWORD),
                ("hDevice", wintypes.HANDLE),
                ("wParam", wintypes.WPARAM),
            ]

        class _ButtonData(ctypes.Structure):
            _fields_ = [
                ("usButtonFlags", wintypes.USHORT),
                ("usButtonData", wintypes.USHORT),
            ]

        class _Buttons(ctypes.Union):
            _fields_ = [
                ("ulButtons", wintypes.ULONG),
                ("button", _ButtonData),
            ]

        class RAWMOUSE(ctypes.Structure):
            _fields_ = [
                ("usFlags", wintypes.USHORT),
                ("buttons", _Buttons),
                ("ulRawButtons", wintypes.ULONG),
                ("lLastX", wintypes.LONG),
                ("lLastY", wintypes.LONG),
                ("ulExtraInformation", wintypes.ULONG),
            ]

        user32.RegisterClassW.argtypes = (ctypes.POINTER(WNDCLASSW),)
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = (
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p)
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DefWindowProcW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.GetMessageW.argtypes = (
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
            wintypes.UINT)
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
        user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
        user32.RegisterRawInputDevices.argtypes = (
            ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT)
        user32.RegisterRawInputDevices.restype = wintypes.BOOL
        user32.GetRawInputData.argtypes = (
            wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
            ctypes.POINTER(wintypes.UINT), wintypes.UINT)
        user32.GetRawInputData.restype = wintypes.UINT
        user32.DestroyWindow.argtypes = (wintypes.HWND,)
        user32.DestroyWindow.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        # `PostThreadMessageW` lives in USER32, not KERNEL32. Asking kernel32 for it
        # raised AttributeError on the watcher thread, which then died before the
        # message-only window existed - and `start()` correctly reported failure.
        # `PostThreadMessageW` 在 USER32 而不是 KERNEL32。向 kernel32 要它会在线程上
        # 抛 AttributeError，线程随即在仅消息窗口建立之前死亡——而 `start()` 如实报告了
        # 失败。
        user32.PostThreadMessageW.argtypes = (
            wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        def on_raw_input(h_raw):
            # Runs for every WM_INPUT; Alt was already checked by the window proc.
            # 对每个 WM_INPUT 运行；Alt 状态已由窗口过程检查过。
            self.mouse_events += 1
            size = wintypes.UINT(0)
            header_size = ctypes.sizeof(RAWINPUTHEADER)
            user32.GetRawInputData(h_raw, self.RID_INPUT, None,
                                   ctypes.byref(size), header_size)
            if size.value <= 0:
                return
            buffer = ctypes.create_string_buffer(size.value)
            copied = user32.GetRawInputData(h_raw, self.RID_INPUT, buffer,
                                            ctypes.byref(size), header_size)
            if copied != size.value:
                return
            header = ctypes.cast(buffer, ctypes.POINTER(RAWINPUTHEADER)).contents
            if header.dwType != self.RIM_TYPEMOUSE:
                return
            mouse = ctypes.cast(ctypes.byref(buffer, header_size),
                                ctypes.POINTER(RAWMOUSE)).contents
            flags = mouse.buttons.button.usButtonFlags
            if not flags & (self.RI_MOUSE_WHEEL | self.RI_MOUSE_HWHEEL):
                return
            delta = ctypes.c_short(mouse.buttons.button.usButtonData).value
            if not delta:
                return
            horizontal = bool(flags & self.RI_MOUSE_HWHEEL)
            self.wheel_events += 1
            with self._lock:
                callback = self._callback
            if callback is None:
                return
            try:
                callback(delta, horizontal)
            except Exception:
                log.exception("scroll callback failed")

        def window_proc(hwnd, message, w_param, l_param):
            try:
                if message == self.WM_INPUT:
                    # CHEAP GATE FIRST: on a real desktop this runs for every
                    # pointer packet, so the Alt test must come before any
                    # `GetRawInputData` call.
                    # 先做"廉价门控"：在真实桌面上它会对每个指针包运行，因此 Alt
                    # 判断必须早于任何 `GetRawInputData` 调用。
                    if user32.GetAsyncKeyState(VK_MENU) & 0x8000:
                        on_raw_input(l_param)
                    return 0
            except Exception:
                log.exception("raw wheel: the window procedure failed")
            return user32.DefWindowProcW(hwnd, message, w_param, l_param)

        self._wndproc_ref = wndproc_type(window_proc)

        class_name = f"GIFManagerRawWheel{os.getpid()}"
        instance = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = instance
        wc.lpszClassName = class_name
        atom = user32.RegisterClassW(ctypes.byref(wc))
        # 1410 = ERROR_CLASS_ALREADY_EXISTS / 1410 = 窗口类已存在
        if not atom and ctypes.get_last_error() != 1410:
            log.warning("raw wheel: RegisterClassW failed (err=%s)",
                        ctypes.get_last_error())
            self._ready.set()
            return

        hwnd = user32.CreateWindowExW(
            0, class_name, "GIFManagerRawWheel", 0, 0, 0, 0, 0,
            wintypes.HWND(self.HWND_MESSAGE), None, instance, None)
        if not hwnd:
            log.warning("raw wheel: CreateWindowExW failed (err=%s)",
                        ctypes.get_last_error())
            self._ready.set()
            return

        device = RAWINPUTDEVICE(0x01, 0x02, self.RIDEV_INPUTSINK, hwnd)
        if not user32.RegisterRawInputDevices(
                ctypes.byref(device), 1, ctypes.sizeof(RAWINPUTDEVICE)):
            log.warning("raw wheel: RegisterRawInputDevices failed (err=%s)",
                        ctypes.get_last_error())
            user32.DestroyWindow(hwnd)
            self._ready.set()
            return

        self._thread_id = kernel32.GetCurrentThreadId()
        # Only the SUCCESS path marks the backend as started; the failure branches
        # above leave it False so `start()` can report the real outcome.
        # 只有"成功"路径把后端标记为已启动；上面的失败分支让它保持 False，使 `start()` 能报告
        # 真实结果。
        self._started = True
        self._ready.set()
        log.info("raw wheel: listening for Alt+wheel (message-only window)")
        message = wintypes.MSG()
        try:
            while True:
                got = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if got <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        finally:
            try:
                user32.DestroyWindow(hwnd)
            except Exception:
                log.exception("raw wheel: DestroyWindow failed")
            self._thread_id = None

    # ---- lifecycle / 生命周期 -------------------------------------------

    def start(self, callback):
        if not IS_WINDOWS or self._running:
            return False
        with self._lock:
            self._callback = callback
            self._running = True
        self._ready.clear()
        self._started = False
        self._thread = threading.Thread(
            target=self._run, name="WinRawWheel", daemon=True)
        self._thread.start()
        # Report the OUTCOME, not just "a thread was started": a bridge that is told
        # "started" while the message-only window failed would keep a dead feature.
        # 报告"结果"而不只是"线程已启动"：仅消息窗口失败时若仍告诉桥"已启动"，留下的
        # 就是一个死掉的功能。
        return self._ready.wait(timeout=2.0) and self._started

    def stop(self):
        if not self._running:
            return True
        self._running = False
        self._started = False
        thread_id = self._thread_id
        if thread_id and _user32 is not None:
            try:
                _user32.PostThreadMessageW(thread_id, self.WM_QUIT, 0, 0)
            except Exception:
                log.exception("raw wheel: cannot post WM_QUIT")
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
        self._thread = None
        with self._lock:
            self._callback = None
        return True


# ===========================================================================
# Input injection / 输入注入
# ===========================================================================

# Win32 INPUT/KEYBDINPUT layout.
#
# The union inside INPUT is as large as its biggest member (MOUSEINPUT = 32
# bytes), so INPUT is 40 bytes total. ctypes must reproduce that layout,
# otherwise SendInput returns ERROR_INVALID_PARAMETER (87).
# Win32 INPUT/KEYBDINPUT 布局。
#
# INPUT 内 union 的大小取最大成员（MOUSEINPUT = 32 字节），故 INPUT 总长 40 字节。
# ctypes 必须复现该布局，否则 SendInput 返回 ERROR_INVALID_PARAMETER(87)。
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002

VK_CONTROL = 0x11
VK_V = 0x56

# Password-field detection. `ES_PASSWORD` is the edit-control style that masks
# input; `EM_GETPASSWORDCHAR` is the mask character a standard edit reports. Both are
# checked because a themed or subclassed edit may keep the style but answer 0, and a
# plain edit can be turned into a password field by setting the mask alone.
# 密码框检测。`ES_PASSWORD` 是遮蔽输入的编辑控件样式；`EM_GETPASSWORDCHAR` 是标准编辑
# 控件报告的遮蔽字符。两者都查，因为带主题或被派生的编辑控件可能保留样式却回答 0，而普通
# 编辑控件也能仅通过设置遮蔽字符变成密码框。
GWL_STYLE = -16
ES_PASSWORD = 0x0020
EM_GETPASSWORDCHAR = 0x00D2
SMTO_ABORTIFHUNG = 0x0002


if _ctypes:
    class _GUITHREADINFO(_ctypes.Structure):
        _fields_ = [
            ("cbSize", _wintypes.DWORD),
            ("flags", _wintypes.DWORD),
            ("hwndActive", _wintypes.HWND),
            ("hwndFocus", _wintypes.HWND),
            ("hwndCapture", _wintypes.HWND),
            ("hwndMenuOwner", _wintypes.HWND),
            ("hwndMoveSize", _wintypes.HWND),
            ("hwndCaret", _wintypes.HWND),
            ("rcCaret", _wintypes.RECT),
        ]


if _ctypes:
    class _KEYBDINPUT(_ctypes.Structure):
        _fields_ = [
            ("wVk", _wintypes.WORD),
            ("wScan", _wintypes.WORD),
            ("dwFlags", _wintypes.DWORD),
            ("time", _wintypes.DWORD),
            ("dwExtraInfo", _ctypes.c_size_t),
        ]

    class _MOUSEINPUT(_ctypes.Structure):
        _fields_ = [
            ("dx", _wintypes.LONG),
            ("dy", _wintypes.LONG),
            ("mouseData", _wintypes.DWORD),
            ("dwFlags", _wintypes.DWORD),
            ("time", _wintypes.DWORD),
            ("dwExtraInfo", _ctypes.c_size_t),
        ]

    class _HARDWAREINPUT(_ctypes.Structure):
        _fields_ = [
            ("uMsg", _wintypes.DWORD),
            ("wParamL", _wintypes.WORD),
            ("wParamH", _wintypes.WORD),
        ]

    class _INPUT(_ctypes.Structure):
        _pack_ = 8  # SDK: INPUT is 8-aligned / SDK：INPUT 按 8 字节对齐

        class _UNION(_ctypes.Union):
            _fields_ = [
                ("ki", _KEYBDINPUT),
                ("mi", _MOUSEINPUT),
                ("hi", _HARDWAREINPUT),
            ]

        _anonymous_ = ("i",)
        _fields_ = [("type", _wintypes.DWORD), ("i", _UNION)]


if _ctypes and IS_WINDOWS:
    # `SendInput` takes a pointer to an array of INPUT structures; without
    # argtypes the byref is converted through the default C rules and the call
    # can be rejected as ERROR_INVALID_PARAMETER on 64-bit.
    # `SendInput` 接收 INPUT 结构数组的指针；没有 argtypes 时 byref 会按默认 C 规则
    # 转换，64 位下可能以 ERROR_INVALID_PARAMETER 被拒绝。
    _user32.SendInput.argtypes = (
        _wintypes.UINT, _ctypes.POINTER(_INPUT), _ctypes.c_int)
    _user32.SendInput.restype = _wintypes.UINT


class WindowsInput(base.InputBackend):
    # Paste into whichever window owned focus, without stealing it.
    #
    # The manager window is a Tool window shown without activating, and a
    # background guard records the last non-manager foreground window. Ctrl+V
    # sent through `SendInput` therefore lands in the chat input even while the
    # user is clicking stickers in the manager.
    # 向此前持有焦点的窗口粘贴，且不抢焦点。
    #
    # 管理器是 Tool 窗口、显示时不激活，后台守卫记录最近一个非管理器的前台窗口。
    # 因此经 `SendInput` 发送的 Ctrl+V 总是落在聊天输入框，即使用户正在管理器里点击
    # 表情。
    name = "windows-sendinput"
    available = IS_WINDOWS

    # One keyboard event (down or up) for a virtual key.
    #
    # The short delay between events lets the target application (a Qt-based
    # chat client in particular) process each keystroke separately; without it,
    # Ctrl+V can be misread as a lone "v" character.
    # 为某个虚拟键发送单个按键事件（按下或抬起）。
    #
    # 事件间的短暂延迟让目标程序（尤其基于 Qt 的聊天客户端）逐个处理按键；否则
    # Ctrl+V 可能被误读为孤立的 "v" 字符。
    def _send_key(self, vk, up=False, delay_ms=8):
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
        key_input = _KEYBDINPUT()
        key_input.wVk = vk
        key_input.dwFlags = KEYEVENTF_KEYUP if up else 0
        payload = _INPUT()
        payload.type = INPUT_KEYBOARD
        payload.ki = key_input
        sent = _user32.SendInput(
            1, _ctypes.byref(payload), _ctypes.sizeof(_INPUT))
        if sent != 1:
            log.warning("input: SendInput failed (vk=%s up=%s err=%s)",
                        vk, up, _ctypes.get_last_error())
            return False
        return True

    def paste_to_foreground(self, delay_ms=50):
        if not IS_WINDOWS:
            return False
        time.sleep(delay_ms / 1000.0)
        ok = True
        try:
            ok &= self._send_key(VK_CONTROL, delay_ms=0)
            time.sleep(0.02)   # hold Ctrl before V / 先稳住 Ctrl
            ok &= self._send_key(VK_V, delay_ms=0)
            time.sleep(0.02)   # brief press duration / 短暂按压
            ok &= self._send_key(VK_V, up=True, delay_ms=0)
            time.sleep(0.02)   # release V before Ctrl / 先松 V 再松 Ctrl
        finally:
            # Always release Ctrl, even when a SendInput call failed: leaving it
            # held would prefix every later keystroke with Ctrl.
            # 无论是否失败都释放 Ctrl：残留按下会让后续所有按键都带 Ctrl 前缀。
            self._send_key(VK_CONTROL, up=True, delay_ms=0)
        return ok

    def foreground_window(self):
        if not IS_WINDOWS:
            return 0
        return int(_user32.GetForegroundWindow() or 0)

    def focused_control_is_password(self):
        # Refuse to paste into a password box.
        #
        # Two checks, cheapest first: the focused control's window style carries
        # `ES_PASSWORD`, or a standard edit control answers `EM_GETPASSWORDCHAR` with a
        # non-zero mask. `SendMessageTimeout` (not `SendMessage`) because the target is
        # another process and a hung chat client must not hang the paste worker.
        #
        # Chromium/UWP input surfaces are not HWND edits, so this cannot see them;
        # that limit is documented rather than papered over.
        # 拒绝向密码框粘贴。
        #
        # 两项检查，最便宜的在前：焦点控件的窗口样式含 `ES_PASSWORD`，或标准编辑控件对
        # `EM_GETPASSWORDCHAR` 回答非零遮蔽字符。用 `SendMessageTimeout`（而不是
        # `SendMessage`），因为目标是另一个进程，一个卡住的聊天客户端不得卡住粘贴工作线程。
        #
        # Chromium/UWP 的输入面不是 HWND 编辑控件，因此看不到它们；该限制被记录，而不是
        # 掩盖。
        if not IS_WINDOWS or _user32 is None or not _ctypes:
            return False
        try:
            foreground = _user32.GetForegroundWindow()
            if not foreground:
                return False
            focus = int(foreground)
            thread = int(_user32.GetWindowThreadProcessId(foreground, None) or 0)
            if thread:
                info = _GUITHREADINFO()
                info.cbSize = _ctypes.sizeof(_GUITHREADINFO)
                _user32.GetGUIThreadInfo.argtypes = (
                    _wintypes.DWORD, _ctypes.POINTER(_GUITHREADINFO))
                if (_user32.GetGUIThreadInfo(thread, _ctypes.byref(info))
                        and info.hwndFocus):
                    focus = int(info.hwndFocus)
            get_long = getattr(_user32, "GetWindowLongPtrW", None)
            if get_long is None:
                get_long = _user32.GetWindowLongW
            get_long.argtypes = (_wintypes.HWND, _ctypes.c_int)
            get_long.restype = _ctypes.c_ssize_t
            style = int(get_long(focus, GWL_STYLE) or 0)
            if style & ES_PASSWORD:
                return True
            result = _wintypes.DWORD(0)
            _user32.SendMessageTimeoutW.argtypes = (
                _wintypes.HWND, _wintypes.UINT, _wintypes.WPARAM,
                _wintypes.LPARAM, _wintypes.UINT, _wintypes.UINT,
                _ctypes.POINTER(_wintypes.DWORD))
            _user32.SendMessageTimeoutW.restype = _ctypes.c_ssize_t
            answered = _user32.SendMessageTimeoutW(
                focus, EM_GETPASSWORDCHAR, 0, 0, SMTO_ABORTIFHUNG, 50,
                _ctypes.byref(result))
            return bool(answered) and bool(result.value)
        except Exception:
            log.exception("input: password-field probe failed")
            return False

    def bring_to_front(self, window_id):
        # AttachThreadInput bypasses the Windows foreground lock so
        # SetForegroundWindow works even though our process was just activated.
        # AttachThreadInput 绕过 Windows 前台锁，使 SetForegroundWindow 即使在本
        # 进程刚被激活时也有效。
        if not IS_WINDOWS or not window_id:
            return False
        try:
            current = _kernel32.GetCurrentThreadId()
            target = _user32.GetWindowThreadProcessId(window_id, None)
            attached = False
            if target:
                attached = bool(_user32.AttachThreadInput(current, target, True))
            _user32.SetForegroundWindow(window_id)
            _user32.BringWindowToTop(window_id)
            if attached:
                _user32.AttachThreadInput(current, target, False)
            return True
        except Exception as exc:
            log.warning("bring_to_front: failed for %s -> %s", window_id, exc)
            return False

    def paste_to_window(self, window_id, delay_ms=50):
        # Deliver WM_PASTE straight to a standard Edit/RichEdit control. Newer
        # chat clients are Qt applications whose input is not a standard edit
        # control, so this returns False and the caller falls back to SendInput.
        # 向标准 Edit/RichEdit 控件直接投递 WM_PASTE。较新的聊天客户端是 Qt 应用，
        # 其输入框不是标准编辑控件，因此返回 False，由调用方回退到 SendInput。
        if not IS_WINDOWS or not window_id:
            return False
        time.sleep(delay_ms / 1000.0)
        edits = self._find_edit_children(window_id)
        if not edits:
            return False
        try:
            _user32.SendMessageW(edits[0], WM_PASTE, 0, 0)
            return True
        except Exception:
            return False

    # Class names of standard text controls across QQ/WeChat builds /
    # QQ/微信各版本中标准文本控件的类名
    _EDIT_CLASSES = frozenset((
        "Edit", "RichEdit20W", "RichEdit20A", "RICHEDIT", "RICHEDIT50W",
        "RichEditD2DPT", "ATL:Edit", "EditW",
    ))

    def _find_edit_children(self, hwnd, depth=0):
        if not hwnd or depth > 4:
            return []
        found = []

        def collect(handle, _param):
            try:
                buffer = _ctypes.create_unicode_buffer(64)
                _user32.GetClassNameW(handle, buffer, 64)
                if buffer.value in self._EDIT_CLASSES:
                    found.append(int(handle))
            except Exception:
                pass
            return True

        callback_type = _ctypes.WINFUNCTYPE(
            _ctypes.c_bool, _wintypes.HWND, _wintypes.LPARAM)
        _user32.EnumChildWindows(hwnd, callback_type(collect), 0)
        if found:
            return found
        for child in self._children_of(hwnd):
            found.extend(self._find_edit_children(child, depth + 1))
        return found

    def _children_of(self, hwnd):
        children = []

        def collect(handle, _param):
            children.append(int(handle))
            return True

        callback_type = _ctypes.WINFUNCTYPE(
            _ctypes.c_bool, _wintypes.HWND, _wintypes.LPARAM)
        _user32.EnumChildWindows(hwnd, callback_type(collect), 0)
        return children

    def focused_child(self, window_id):
        # The window that currently owns keyboard focus in `window_id`'s thread,
        # or 0. / `window_id` 所在线程当前持有键盘焦点的窗口，无则 0。
        if not IS_WINDOWS or not window_id:
            return 0
        try:
            class _GUITHREADINFO(_ctypes.Structure):
                _fields_ = [
                    ("cbSize", _wintypes.DWORD),
                    ("flags", _wintypes.DWORD),
                    ("hwndActive", _wintypes.HWND),
                    ("hwndFocus", _wintypes.HWND),
                    ("hwndCapture", _wintypes.HWND),
                    ("hwndMenuOwner", _wintypes.HWND),
                    ("hwndMoveSize", _wintypes.HWND),
                    ("hwndCaret", _wintypes.HWND),
                    ("rcCaret", _wintypes.RECT),
                ]

            thread_id = _user32.GetWindowThreadProcessId(window_id, None)
            info = _GUITHREADINFO()
            info.cbSize = _ctypes.sizeof(_GUITHREADINFO)
            if not _user32.GetGUIThreadInfo(thread_id, _ctypes.byref(info)):
                return 0
            return int(info.hwndFocus or 0)
        except Exception:
            return 0

    def owns_window(self, window_id):
        # True when the window belongs to this process, so the focus tracker can
        # ignore our own dialogs, settings page and file pickers.
        # 窗口属于本进程时为 True，使焦点跟踪器能忽略自己的对话框、设置页与文件
        # 选择器。
        if not IS_WINDOWS or not window_id:
            return False
        try:
            pid = _wintypes.DWORD()
            _user32.GetWindowThreadProcessId(window_id, _ctypes.byref(pid))
            return pid.value == os.getpid()
        except Exception:
            return False


# ===========================================================================
# GPU preference / GPU 首选项
# ===========================================================================

class WindowsGpuPreference(base.GpuPreferenceBackend):
    # Windows per-application GPU preference.
    #
    # Stored at HKCU\Software\Microsoft\DirectX\UserGpuPreferences, keyed by the
    # FULL PATH of the process image, with the value "GpuPreference=<n>;".
    # Windows keys on the executable that is actually running — `python.exe`
    # when started from source, the packaged exe when frozen — so the script
    # path must never be used as the key.
    # Windows 按应用的 GPU 首选项。
    #
    # 存于 HKCU\Software\Microsoft\DirectX\UserGpuPreferences，以"进程映像"的完整
    # 路径为键，值为 "GpuPreference=<n>;"。Windows 以真正运行的可执行文件为键——
    # 源码运行时是 python.exe，打包后是应用 exe——因此绝不能拿脚本路径当键。
    name = "windows-registry"
    available = IS_WINDOWS

    REG_PATH = r"Software\Microsoft\DirectX\UserGpuPreferences"
    DISPLAY_CLASS = (r"SYSTEM\CurrentControlSet\Control\Class"
                     r"\{4d36e968-e325-11ce-bfc1-08002be10318}")

    SYSTEM = gpu_policy.PREF_SYSTEM
    POWER = gpu_policy.PREF_POWER
    HIGH = gpu_policy.PREF_HIGH

    def current_executable(self):
        # The process image, which is what Windows keys the preference on.
        # 进程映像，即 Windows 用作首选项键的对象。
        try:
            executable = sys.executable
        except Exception:
            executable = ""
        return os.path.abspath(executable) if executable else ""

    def legacy_executable(self):
        # The script path an older release wrongly used as the registry key.
        #
        # ONLY this application's own launcher qualifies: `sys.argv[0]` is
        # whatever script the interpreter was started with — a test file, or any
        # script the user runs — and deleting its GPU entry would silently
        # discard a preference the user created for that program.
        # 旧版本误用作注册表键的脚本路径。
        #
        # 只有本程序自己的启动脚本才算：`sys.argv[0]` 是解释器启动时使用的任意脚本
        # （测试文件、用户自己的脚本），删除它的 GPU 项会静默丢弃用户为那个程序建立
        # 的偏好。
        if getattr(sys, "frozen", False) or not _winreg:
            return ""
        script = (sys.argv[0] if sys.argv else "") or ""
        if not script:
            return ""
        script = os.path.abspath(script)
        if os.path.basename(script).lower() not in (
                "main.py", "main.pyw", "gifmanager.py", "gifmanager.pyw"):
            return ""
        from gifmanager.core import paths

        if os.path.dirname(script) != paths.project_root():
            return ""
        return script

    def apply(self, executable, preference):
        if not IS_WINDOWS or not _winreg or not executable:
            return False
        preference = gpu_policy.clamp_preference(preference)
        try:
            key = _winreg.CreateKeyEx(
                _winreg.HKEY_CURRENT_USER, self.REG_PATH, 0, _winreg.KEY_SET_VALUE)
        except OSError as exc:
            log.warning("gpu_preference: cannot open the registry key -> %s", exc)
            return False
        try:
            # Drop the legacy entry that used the script path as the key: it
            # never matched, so it only confused things.
            # 删除旧版用脚本路径作为键的残留项：它永远不会被匹配，只会造成误解。
            legacy = self.legacy_executable()
            if legacy and legacy != executable:
                try:
                    _winreg.DeleteValue(key, legacy)
                except FileNotFoundError:
                    pass
            if preference == gpu_policy.PREF_SYSTEM:
                # Remove the override so Windows decides again /
                # 删除覆盖项，交回 Windows 决定
                try:
                    _winreg.DeleteValue(key, executable)
                except FileNotFoundError:
                    pass
            else:
                _winreg.SetValueEx(
                    key, executable, 0, _winreg.REG_SZ,
                    gpu_policy.WINDOWS_VALUE_TEMPLATE.format(preference))
            return True
        except OSError as exc:
            log.warning("gpu_preference: write failed -> %s", exc)
            return False
        finally:
            _winreg.CloseKey(key)

    def get(self, executable):
        if not IS_WINDOWS or not _winreg or not executable:
            return None
        try:
            key = _winreg.OpenKey(
                _winreg.HKEY_CURRENT_USER, self.REG_PATH, 0, _winreg.KEY_READ)
        except OSError:
            return None
        try:
            value, _type = _winreg.QueryValueEx(key, executable)
        except OSError:
            return None
        finally:
            _winreg.CloseKey(key)
        return gpu_policy.parse_windows_value(value)

    def list_adapters(self):
        # Installed display adapters, REGISTRY FIRST.
        #
        # The registry read gives exactly the names Device Manager shows and
        # costs microseconds. The PowerShell route it used to take cost about
        # two seconds, mangled non-ASCII names on a Chinese system (CP936 pipe
        # decoded as UTF-8) and was the first thing to break in a frozen build,
        # where it left the adapter list empty.
        # 已安装的显示适配器，优先读注册表。
        #
        # 注册表读到的名字与设备管理器完全一致且耗时微秒级。此前走的 PowerShell
        # 路线约需两秒、在中文系统上还会把非 ASCII 名称弄乱（CP936 管道按 UTF-8
        # 解码），并且在打包后最先失效，那时适配器列表为空。
        if not IS_WINDOWS:
            return []
        names = self._adapters_from_registry()
        if names:
            return names
        return self._adapters_from_powershell()

    def _adapters_from_registry(self):
        if not _winreg:
            return []
        names = []
        try:
            key = _winreg.OpenKey(
                _winreg.HKEY_LOCAL_MACHINE, self.DISPLAY_CLASS, 0, _winreg.KEY_READ)
        except OSError:
            return []
        try:
            index = 0
            while True:
                try:
                    sub = _winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                # Adapter subkeys are exactly four digits /
                # 适配器子键恰好是四位数字
                if len(sub) != 4 or not sub.isdigit():
                    continue
                try:
                    with _winreg.OpenKey(key, sub, 0, _winreg.KEY_READ) as subkey:
                        name = _winreg.QueryValueEx(subkey, "DriverDesc")[0]
                except OSError:
                    continue
                name = str(name).strip()
                if name and name not in names:
                    names.append(name)
        finally:
            _winreg.CloseKey(key)
        return names

    def _adapters_from_powershell(self):
        # Fallback only, for the unlikely case where the class key is
        # unreadable. UTF-8 is forced on the PowerShell side: a Chinese Windows
        # otherwise encodes the pipe as CP936, so a non-ASCII adapter name
        # decoded as UTF-8 became U+FFFD and was dropped as unclassifiable.
        # 仅作回退，用于类键不可读（很少见）的情况。PowerShell 侧强制 UTF-8：否则
        # 中文 Windows 会用 CP936 编码管道，非 ASCII 的显卡名按 UTF-8 解码变成
        # U+FFFD，随后因无法分类而被丢弃。
        try:
            completed = process.run_capture(
                ["powershell", "-NoProfile", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                 "(Get-CimInstance Win32_VideoController).Name"],
                timeout=5)
        except (OSError, Exception):
            return []
        text = process.decode_output(completed.stdout)
        if not text.strip():
            text = process.decode_output(completed.stdout, preferred="mbcs")
        return [
            line.strip().replace("\ufffd", "").strip()
            for line in text.splitlines()
            if line.strip().replace("\ufffd", "").strip()
        ]

    def process_adapters(self):
        # Which GPU adapters THIS process has used, from the per-process GPU
        # performance counters. An empty result is the honest answer for a
        # Qt-Widgets application: its interface is painted by the CPU raster
        # engine, so a per-app preference has no GPU work of ours to route.
        # 本进程实际用过的显卡，取自按进程的 GPU 性能计数器。对 Qt Widgets 程序
        # 而言"空"就是诚实答案：界面由 CPU 光栅引擎绘制，按应用首选项没有属于本
        # 进程的 GPU 工作可分派。
        if not IS_WINDOWS:
            return []
        try:
            script = (
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                "Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_"
                "GPUEngine | Where-Object { $_.Name -like 'pid_%d_*' } | "
                "ForEach-Object { $_.Name }" % os.getpid())
            completed = process.run_capture(
                ["powershell", "-NoProfile", "-Command", script], timeout=8)
        except (OSError, Exception):
            return []
        luids = []
        for line in process.decode_output(completed.stdout).splitlines():
            match = re.search(r"luid_0x[0-9a-fA-F]+_0x([0-9a-fA-F]+)", line)
            if match:
                luid = "0x" + match.group(1).upper()
                if luid not in luids:
                    luids.append(luid)
        return luids


# ===========================================================================
# Autostart / 开机自启
# ===========================================================================

class WindowsAutostart(base.AutostartBackend):
    # "Start with Windows" through the per-user Run key.
    #
    # The user-level key needs no elevation, which is why the machine-level
    # equivalent is never touched.
    # 通过按用户的 Run 键实现"开机自启"。
    #
    # 用户级键不需要提权，因此绝不触碰机器级对应项。
    name = "windows-run-key"
    available = IS_WINDOWS

    REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

    def is_enabled(self, app_id):
        if not IS_WINDOWS or not _winreg:
            return False
        try:
            key = _winreg.OpenKey(
                _winreg.HKEY_CURRENT_USER, self.REG_PATH, 0, _winreg.KEY_READ)
        except OSError:
            return False
        try:
            value, _type = _winreg.QueryValueEx(key, app_id)
            return bool(value)
        except OSError:
            return False
        finally:
            _winreg.CloseKey(key)

    def set_enabled(self, app_id, command, enabled):
        if not IS_WINDOWS or not _winreg:
            return False
        try:
            key = _winreg.OpenKey(
                _winreg.HKEY_CURRENT_USER, self.REG_PATH, 0,
                _winreg.KEY_SET_VALUE | _winreg.KEY_QUERY_VALUE)
        except OSError as exc:
            log.warning("autostart: cannot open the Run key -> %s", exc)
            return False
        try:
            if enabled:
                _winreg.SetValueEx(key, app_id, 0, _winreg.REG_SZ, command)
            else:
                try:
                    _winreg.DeleteValue(key, app_id)
                except FileNotFoundError:
                    pass
            return True
        except OSError as exc:
            log.warning("autostart: write failed -> %s", exc)
            return False
        finally:
            _winreg.CloseKey(key)

    @staticmethod
    def command_for(executable, arguments=()):
        # Quote both parts: a path with spaces is otherwise split by the shell
        # that runs the Run entry.
        # 两部分都加引号：否则含空格的路径会被执行 Run 项的外壳拆开。
        parts = [f'"{executable}"' if " " in executable else executable]
        parts.extend(f'"{a}"' if " " in a else a for a in arguments)
        return " ".join(parts)


# ===========================================================================
# Registration / 注册
# ===========================================================================

SERVICES = {
    "single_instance": WindowsSingleInstance,
    "window": WindowsWindow,
    "hotkeys": WindowsHotkeyBackend,
    "scroll": WindowsScrollWatcher,
    "input": WindowsInput,
    "gpu_preference": WindowsGpuPreference,
    "autostart": WindowsAutostart,
}

PLATFORM_KEY = "win32"

# Where QSettings kept 1.0.6's settings. `QSettings("GIFManager", "GIFManager")`
# maps to HKCU\Software\<organization>\<application>, which is this key.
# 1.0.6 的设置存放位置。`QSettings("GIFManager", "GIFManager")` 映射到
# HKCU\Software\<组织>\<应用>，也就是这个键。
LEGACY_SETTINGS_KEY = r"Software\GIFManager\GIFManager"


def legacy_settings():
    # Read 1.0.6's QSettings values, or an empty mapping when there is nothing to
    # read. Kept here rather than in a front-end because the registry is a Windows
    # fact, and this module is the only one allowed to know it.
    #
    # Qt writes most values as REG_SZ, so numbers arrive as strings; the settings
    # schema's coercion handles that, which is why nothing is converted here.
    # 读取 1.0.6 的 QSettings 取值，没有可读内容时返回空映射。放在这里而不是前端，因为
    # 注册表是一个 Windows 事实，而本模块是唯一被允许知道它的地方。
    #
    # Qt 把多数取值写成 REG_SZ，因此数字以字符串形式到达；设置 schema 的强制转换会处理
    # 这一点，所以此处不做任何转换。
    if not IS_WINDOWS or _winreg is None:
        return {}
    values = {}
    try:
        key = _winreg.OpenKey(_winreg.HKEY_CURRENT_USER, LEGACY_SETTINGS_KEY)
    except OSError:
        return {}
    try:
        count = _winreg.QueryInfoKey(key)[1]
        for index in range(count):
            try:
                name, data, _kind = _winreg.EnumValue(key, index)
            except OSError:
                continue
            values[str(name)] = data
    finally:
        _winreg.CloseKey(key)
    return values


def register():
    base.Platform.REGISTRY["win32"] = __name__
    base.Platform.REGISTRY["cygwin"] = __name__


register()
