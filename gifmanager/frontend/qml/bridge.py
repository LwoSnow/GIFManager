"""The one object QML sees: `BackendBridge`.

QML reaches Python through context properties, and every one of them has to be a
`QObject` with properties and slots — a plain Python object's attributes are not
visible to the QML engine. This module is that boundary, and it is deliberately
the ONLY place that knows both worlds: the rest of the backend stays
toolkit-free, and the QML files never import Python.

# Why this replaces the Qt Widgets adapter

`frontend/qt/bridge.py` existed to re-emit backend callbacks as Qt signals so
widgets could connect to them, and to forward unknown attributes to the store so
ported widget code kept working. QML needs neither: it binds to properties and
calls slots, so this bridge exposes intent ("select this group", "copy this
sticker") rather than proxying an object graph.

QML 看到的唯一对象：`BackendBridge`。

QML 通过上下文属性访问 Python，而其中每一个都必须是带属性与槽的 `QObject`——普通
Python 对象的属性对 QML 引擎不可见。本模块就是这个边界，且刻意是唯一同时了解两个世界的
地方：后端其余部分保持与工具包无关，QML 文件也从不导入 Python。

# 为什么它取代了 Qt Widgets 适配器

`frontend/qt/bridge.py` 的存在是为了把后端回调重新以 Qt 信号发出以供控件连接，并把未知
属性转发给存储使移植来的控件代码继续工作。QML 两者都不需要：它绑定属性、调用槽，因此本
桥暴露的是"意图"（"选中该分组"、"复制这张贴纸"），而不是代理一张对象图。
"""
import json
import logging

from PySide6.QtCore import Property, QObject, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication

from gifmanager import APP_NAME, __version__
from gifmanager.core import settings as schema
from gifmanager.core.store import schema as store_schema
from gifmanager.frontend.qml.animator import StickerAnimator
from gifmanager.frontend.qml.conversion import ConversionService
from gifmanager.frontend.qml.importer import ImportService
from gifmanager.frontend.qml.models import GroupListModel, StickerListModel
from gifmanager.frontend.qml.services import HotkeyService, TrayService
from gifmanager.frontend.qml.settings_model import SettingsRowModel

log = logging.getLogger("GIFManager")

# Status message durations, in milliseconds. Named because the difference
# between "a copy succeeded" and "a copy failed" is how long the user needs.
# 状态消息的显示时长（毫秒）。命名是因为"复制成功"与"复制失败"需要的阅读时间不同。
STATUS_BRIEF_MS = 2000
STATUS_NORMAL_MS = 3200
STATUS_LONG_MS = 6000

# The project's home page. Declared once, here, because the About page shows it and clicking it
# opens it — two uses that must not be able to disagree.
# 项目主页。只在此声明一次，因为关于页显示它、点击它打开它——两种用途不允许产生分歧。
REPOSITORY_URL = "https://github.com/LwoSnow/GIFManager"

# Card scale bounds, mirroring the schema's clamps. Alt+wheel moves in steps of
# this fraction, exactly like the original project's grid.
# 卡片缩放边界，与 schema 的钳制一致。Alt+滚轮按该步进调整，与原项目的网格相同。
CARD_SCALE_STEP = 0.02

# How long after the last Alt+wheel notch the new card scale is written to disk.
# Long enough to collapse one gesture into a single settings write, short enough
# that quitting right after a zoom still persists it (detach flushes it anyway).
# 最后一格 Alt+滚轮之后多久把新的卡片缩放写入磁盘。长到足以把一次手势合并为一次设置写入，
# 又短到缩放后立刻退出也能保存（detach 无论如何都会冲刷一次）。
CARD_SCALE_PERSIST_MS = 300

# QSettings identity for front-end session state (window geometry). The original
# project used the same organization/application pair, so a geometry saved by it
# is restored here rather than lost on migration.
# 前端会话状态（窗口几何）的 QSettings 标识。与原项目使用同一 organization/application
# 组合，因此原项目保存的几何在此被恢复，而不是在迁移中丢失。
SESSION_ORGANIZATION = "GIFManager"
SESSION_APPLICATION = "GIFManager"

# Longest text a sticker may hold.
#
# Bounded because a text sticker is drawn inside a card, not in a text view: a
# thousand-character entry would be unreadable there and would slow every card's
# layout. The limit is stated in the refusal message rather than the input silently
# truncating.
# 贴纸可容纳的最长文本。
#
# 设界限是因为文字贴纸绘制在卡片内而非文本视图里：一千字的条目在那里无法阅读，还会拖慢每张
# 卡片的布局。该上限在拒绝消息中说明，而不是让输入被静默截断。
MAX_TEXT_STICKER_CHARS = 200


def _group_error_key(error):
    # Map the store's `last_group_error` to a translation key.
    #
    # Matched against the store's own constants rather than against substrings of them.
    # The first version searched for words like "duplicate", which happens to work for
    # today's values and would break silently the moment one is reworded — and a silent
    # break here means a wrong message, not a crash, so nothing would catch it.
    # 与存储层自己的常量比较，而不是比较它们的子串。第一个版本搜索 "duplicate" 之类的词，
    # 这对今天的取值恰好可用，而一旦某个取值改写就会静默失效——而这里的静默失效意味着消息
    # 错误而不是崩溃，因此没有任何东西会抓到它。
    from gifmanager.core.store import groups as group_store

    if not error:
        return "group_rename_failed"
    mapping = {
        group_store.ERROR_DUPLICATE: "group_name_taken",
        group_store.ERROR_INVALID: "group_name_unusable",
        group_store.ERROR_DIR: "group_dir_locked",
        group_store.ERROR_MISSING: "group_missing",
    }
    return mapping.get(str(error).strip().lower(), "group_rename_failed")


class _HotkeyCaptureFilter(QObject):
    # The application-wide key sink used while the settings window is recording a shortcut.
    #
    # Lives at module level rather than inside `beginHotkeyCapture` so it is a stable class: a
    # filter
    # defined inside a method is a fresh type on every call, which makes it impossible to compare
    # and
    # therefore impossible to be sure `removeEventFilter` targets the same object that was
    # installed.
    # 设置窗口录制快捷键期间使用的应用级按键接收器。
    #
    # 放在模块级而不是 `beginHotkeyCapture` 内部，是为了得到一个稳定的类：在方法内定义的过滤器每次
    # 调用都是新类型，因而无法比较，也就无法保证 `removeEventFilter` 移除的是当初安装的那个对象。

    def __init__(self, bridge):
        super().__init__()
        self._bridge = bridge

    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent

        # A CLICK ends the capture, because a capture that outlives its field keeps
        # swallowing every keystroke: the user clicks into the search box, types, and
        # the first character is silently committed as the new global hotkey. The
        # arming click itself cannot reach here (capture starts on its release), so
        # this only ever fires for a click somewhere else.
        # 一次"点击"结束捕获，因为比字段活得更久的捕获会持续吞掉每一次击键：用户点进搜索框、
        # 开始打字，第一个字符就被静默提交为新的全局热键。武装捕获的那次点击走不到这里
        # （捕获在其释放时才启动），因此这里只对别处的点击生效。
        if event.type() in (QEvent.Type.MouseButtonPress,
                            QEvent.Type.MouseButtonDblClick):
            bridge = self._bridge
            if getattr(bridge, "_hotkey_field", ""):
                bridge.endHotkeyCapture()
            return False
        if event.type() not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        bridge = self._bridge
        if not bridge._hotkey_field:
            # Not armed: let everything through untouched.
            # 未处于待捕获：一切原样通过。
            return False
        try:
            if event.type() == QEvent.Type.KeyPress:
                return bridge._capture_hotkey_event(event)
            # While armed, key RELEASES are swallowed too. Otherwise the release of the very key
            # that
            # was just captured would reach whatever has focus and could activate a button.
            # 待捕获期间，按键"释放"也一并吞掉。否则刚被捕获的那个键的释放事件会到达持有焦点者，
            # 并可能激活某个按钮。
            return True
        except RuntimeError:
            # The bridge was destroyed while the filter was still installed (window closed during a
            # capture). Drop the filter rather than raising into Qt's event loop.
            # 过滤器仍在安装状态时桥被销毁（捕获期间关闭了窗口）。丢弃过滤器，而不是向 Qt 事件循环抛出。
            return False


class BackendBridge(QObject):
    # Application state exposed to QML: navigation, the current view's data, the
    # status line, and the commands a menu or a palette can invoke.
    # 暴露给 QML 的应用状态：导航、当前视图数据、状态行，以及菜单或命令面板可调用的命令。

    # Emitted with (message, timeout_ms). QML shows it in the status bar, so the
    # bridge does not need to know a status bar exists.
    # 发出 (消息, 超时毫秒)。QML 在状态栏显示它，因此本桥无需知道状态栏的存在。
    statusMessage = Signal(str, int)
    # Emitted after any change that affects the visible sticker list /
    # 任何影响可见贴纸列表的变更之后发出
    libraryChanged = Signal()
    # Emitted at the START of a library change, before the models are replaced.
    #
    # `libraryChanged` arrives AFTER the reload, and a `GridView` resets `contentY` when its
    # model is
    # replaced - so a handler on it reads the already-reset position and cannot restore
    # anything. The
    # front-end needs the offset from BEFORE the swap, which is what this signal is for.
    # 在素材库发生变化"开始时"发出，即模型被替换之前。
    #
    # `libraryChanged` 在重载"之后"到达，而模型被替换时 `GridView` 会重置 `contentY`——因此挂在它上面的
    # 处理器读到的是已被重置的位置，恢复不了任何东西。前端需要的是"替换之前"的偏移，本信号正是为此存在。
    libraryAboutToChange = Signal()
    # Emitted after a settings change, with the changed field names /
    # 设置变更后发出，带发生变化的字段名
    settingsChanged = Signal("QVariantList")
    # Emitted when the active language changed /
    # 当前语言变更时发出
    languageChanged = Signal(str)
    # Emitted with a message key QML should present in a dialog /
    # 发出一个消息键，QML 应将其呈现在对话框中
    dialogRequested = Signal(str, str, str)
    # Emitted when the active navigation entry changed. Declared here with the
    # other signals: a `Signal` assigned inside a method body would create an
    # attribute on the INSTANCE, which the QML engine never sees as a signal.
    # 导航项变更时发出。在此与其他信号一起声明：在方法体内赋值的 `Signal` 会在"实例"上
    # 创建属性，而 QML 引擎绝不会把它当作信号。
    viewChanged = Signal()
    # Emitted when the tray became available, which can change after `attach_window`
    # supplies an icon.
    # 托盘变为可用时发出；在 `attach_window` 提供图标之后这一点可能改变。
    trayChanged = Signal()
    # Re-emission of the sticker model's count changes, so properties derived from
    # the loaded rows (the masonry column count) have a notify signal that fires
    # on a group switch — `libraryChanged` does not fire there.
    # 转发贴纸模型的计数变更，使由已加载行导出的属性（瀑布流列数）拥有会在切换分组时
    # 触发的 notify 信号——`libraryChanged` 在那里不触发。
    stickerCountChanged = Signal()
    # A global Alt+wheel notch, forwarded from the platform's low-level hook. It is a
    # signal because the hook fires on its own thread and Qt must queue it back to the
    # GUI thread before any QML property is touched.
    # 一次全局 Alt+滚轮，来自平台的低级钩子。用信号是因为钩子在自身线程上触发，Qt 必须
    # 把它排队回 GUI 线程之后才能触碰任何 QML 属性。
    globalWheel = Signal(int, bool)
    # Background GPU probe result: {"installed": [...], "process": [...]}. The probe
    # shells out to PowerShell for the per-process counters, so it runs on a worker
    # thread and comes back through this signal (Qt queues it onto the GUI thread).
    # 后台显卡探测结果：{"installed": [...], "process": [...]}。探测为取进程计数器会调用
    # PowerShell，因此在工作线程上运行并经此信号返回（Qt 会把它排队到 GUI 线程）。
    gpuProbeFinished = Signal(dict)
    # Emitted when the paste was deliberately skipped, e.g. because the focused
    # control is a password field. The worker thread emits it; Qt queues the delivery.
    # 粘贴被刻意跳过时发出，例如焦点控件是密码框。由工作线程发出，Qt 会排队投递。
    pasteSkipped = Signal(str)
    # The search keyword changed. Separate from `libraryChanged`, because a filter
    # that leaves the same rows still has to re-render the highlight.
    # 搜索关键词变化。与 `libraryChanged` 分开，因为过滤后剩下的行相同也仍需重绘高亮。
    keywordChanged = Signal()

    def __init__(self, adapter, theme, parent=None):
        super().__init__(parent)
        self._adapter = adapter
        self._theme = theme
        self.apply_theme_palette()
        self._view_index = 0
        self._keyword = ""
        self._status = ""
        # The QML root window (set by `attach_window`) and the focus tracker it
        # starts. Both back the auto-paste send path.
        # QML 根窗口（由 `attach_window` 设置）与它启动的焦点跟踪器。两者支撑自动
        # 粘贴发送路径。
        self._window = None
        self._focus_tracker = None
        # The Alt+wheel window filter, installed once with the root window.
        # 随根窗口安装一次的 Alt+滚轮过滤器。
        self._alt_wheel_filter = None
        # The Ctrl+V filter: see `_install_text_paste_filter`.
        # Ctrl+V 过滤器：见 `_install_text_paste_filter`。
        self._paste_filter = None
        self._focus_clear_filter = None
        # The platform's global Alt+wheel hook, when the platform has one.
        # 平台的全局 Alt+滚轮钩子（平台提供时）。
        self._scroll_watcher = None
        # Hotkey capture state: the armed field name and the installed event filter.
        # 热键捕获状态：处于待捕获的字段名与已安装的事件过滤器。
        self._hotkey_field = ""
        self._hotkey_filter = None
        # Bumped on every language change; QML `trE` bindings read it as their
        # retranslation dependency.
        # 每次语言变更自增；QML 的 `trE` 绑定将其读取为重翻译依赖。
        self._language_epoch = 0
        # The viewport width the page reported (for text masonry packing) and the
        # per-column proxy cache built from it.
        # 页面报告的视口宽度（供文字瀑布流摊列）与由其构建的每列代理缓存。
        self._viewport_width = 0
        self._column_proxies = {}
        # Throttles the sticker-list refresh during an import; created lazily by
        # `_schedule_import_refresh`.
        # 导入期间对贴纸列表刷新做节流；由 `_schedule_import_refresh` 惰性创建。
        self._import_refresh_timer = None
        # Persists the Alt+wheel card scale once the gesture settles; created
        # lazily by `adjustCardScale`.
        # Alt+滚轮卡片缩放在手势稳定后持久化一次；由 `adjustCardScale` 惰性创建。
        self._scale_persist_timer = None
        # Worker pool that performs the ~120 ms platform paste off the GUI thread;
        # created lazily by `_paste_pool`.
        # 在 GUI 线程之外执行约 120 毫秒平台粘贴的工作线程池；由 `_paste_pool` 惰性创建。
        self._send_pool = None

        self._groups = GroupListModel(adapter.backend, self)
        self._stickers = StickerListModel(adapter.backend, self)
        self._stickers.countChanged.connect(self.stickerCountChanged)
        self._settings_model = SettingsRowModel(adapter, self)
        # The importer owns its worker thread and reports progress as properties, so
        # QML binds to it rather than watching for refreshes.
        # 导入器持有其工作线程并以属性报告进度，因此 QML 绑定到它而不是等待刷新。
        self._importer = ImportService(adapter.backend, self)
        self._importer.finished.connect(self._on_import_finished)
        # Refresh the list as each chunk lands, so a large import fills the grid
        # while it runs instead of appearing to do nothing until the end.
        # 每完成一块就刷新列表，使大批量导入在进行中就把网格填满，而不是看起来一直没动静直到
        # 结束。
        self._importer.chunkImported.connect(self._on_import_chunk)

        # Library-wide GIF conversion. It drives the store's small conversion methods
        # one batch per event-loop turn; see `conversion.py` for why it must not call
        # the all-at-once store method from this thread.
        # 全库 GIF 转换。它每轮事件循环驱动存储层的小批量转换方法；为什么不能在本线程
        # 调用"一次做完"的存储方法，见 `conversion.py`。
        self._converter = ConversionService(adapter.backend, self)
        self._converter.finished.connect(self._on_convert_finished)

        # The GPU probe is the one settings action that talks to Windows for SECONDS
        # (PowerShell reading per-process GPU counters). It therefore runs on a worker
        # thread; the result comes back through a queued signal, never by touching the
        # settings model from that thread.
        # GPU 探测是唯一会与 Windows 对话"数秒"的设置动作（PowerShell 读取按进程的 GPU
        # 计数器）。因此它在工作线程上运行；结果经排队信号返回，绝不从那个线程触碰设置模型。
        self._gpu_probe_running = False
        self._gpu_probe_done = False
        self.gpuProbeFinished.connect(self._apply_gpu_probe)
        self.pasteSkipped.connect(self._on_paste_skipped)

        # The tray and the global hotkey are created WITHOUT a window: the tray needs
        # one only for its icon, and `attach_window` supplies it once the QML root
        # object exists. Both report `available`, so a session without a tray or a
        # platform without hotkey support simply leaves the corresponding QML surface
        # hidden.
        # 托盘与全局热键在"没有窗口"的情况下创建：托盘只为了图标才需要窗口，而
        # `attach_window` 会在 QML 根对象存在后提供它。两者都报告 `available`，因此在没有
        # 托盘的会话或没有热键支持的平台上，对应的 QML 界面会直接隐藏。
        self._tray = TrayService(parent=self)
        self._tray.toggleRequested.connect(self.toggleWindowRequested)
        self._tray.settingsRequested.connect(self.openSettingsRequested)
        self._tray.quitRequested.connect(self.quit)
        self._tray.copyRequested.connect(self.copySelectionRequested)
        self.hotkey = HotkeyService(adapter.backend, parent=self)
        self.hotkey.pressed.connect(self.toggleWindowRequested)

        # GIF playback. ONE animator for the whole interface, because a timer per card
        # would mean hundreds of timers for a full grid.
        #
        # It honours the EXISTING render-mode settings rather than adding new ones:
        # `gif_render_mode` already means "auto or a manual cap", and `gif_render_count`
        # already means how many, so playback obeys the switch the settings page already
        # shows instead of introducing a second, conflicting control.
        # GIF 播放。整个界面一个动画器，因为每卡片一个定时器意味着一屏网格有数百个定时器。
        #
        # 它遵循"已有"的渲染模式设置，而不是新增设置：`gif_render_mode` 已经表示"自动或手动
        # 上限"，`gif_render_count` 已经表示多少个，因此播放遵守设置页已经显示的那个开关，
        # 而不是引入第二个相互冲突的控件。
        self._animator = StickerAnimator(adapter.backend, parent=self)
        self._apply_animation_settings()

        # The updater. It schedules its own delayed first check, so nothing here has to
        # remember to start it.
        # 更新器。它自行安排延迟的首次检查，因此这里无需记得启动它。
        from gifmanager.frontend.qml.updates import UpdateService

        platform_key = ""
        try:
            from gifmanager import platform as platform_layer

            platform_key = platform_layer.current().key
        except Exception:
            log.exception("bridge: cannot resolve the platform key")
        self._updater = UpdateService(adapter.backend, platform_key, parent=self)
        self._updater.start()
        # A notch of the global Alt+wheel, delivered on the GUI thread by the queued
        # signal connection.
        # 一次全局 Alt+滚轮，经队列信号连接在 GUI 线程上投递。
        self.globalWheel.connect(self._apply_global_wheel)

        # The settings model applies edits itself, so a change it made must not be
        # announced a second time through the backend subscription.
        # 设置模型自行应用编辑，因此它做出的变更不得经后端订阅被第二次宣告。
        self._unsubscribe = adapter.backend.subscribe(self._on_backend_change)
        adapter.library_changed.connect(self._on_library_changed)
        adapter.language_changed.connect(self._on_language_changed)

        # Load the settings rows once, now, instead of relying on the page's
        # `Component.onCompleted` to do it. The page's handler races the parent's
        # assignment of the `app` property, and losing that race leaves the settings
        # list empty until the user navigates away and back — a bug that only shows
        # up in a freshly created window, which is exactly where a smoke test looks.
        #
        # 在此立即加载一次设置行，而不是依赖页面的 `Component.onCompleted`。页面的处理器
        # 与父级对 `app` 属性的赋值存在竞态，输掉竞态会让设置列表保持为空，直到用户切走再
        # 切回——这个缺陷只在新创建的窗口中显现，而那正是冒烟测试观察的地方。
        self._settings_model.load()

        self._restore_group()

    def detach(self):
        # Stop the import job and the platform services before anything else. The
        # import feeds the store, and closing the store under a running chunk would
        # fail inside a timer callback; the hotkey holds an OS registration that must
        # be released, or the combination stays taken after this process exits.
        # 在一切之前停掉导入任务与平台服务。导入在喂存储层，而在块运行中关闭存储层会在定时器
        # 回调里失败；热键持有必须释放的系统注册，否则该组合在本进程退出后仍被占用。
        importer = getattr(self, "importer", None)
        if importer is not None:
            importer.shutdown()
        # Flush a pending card-scale write and stop the throttled refresh, or the
        # last zoom gesture would be lost and a queued import refresh would fire
        # against a closing store.
        # 冲刷待写入的卡片缩放并停掉节流刷新，否则最后一次缩放手势会丢失，而排队的导入刷新
        # 会对着正在关闭的存储触发。
        if self._scale_persist_timer is not None:
            self._scale_persist_timer.stop()
            self._persist_card_scale()
        if self._import_refresh_timer is not None:
            self._import_refresh_timer.stop()
        # Wait for a paste that is mid-flight: it holds no Qt object, but the
        # process must not tear the platform backend down under it.
        # 等待仍在进行中的粘贴：它不持有 Qt 对象，但进程不得在它下面拆掉平台后端。
        if self._send_pool is not None:
            try:
                self._send_pool.waitForDone(2000)
            except RuntimeError:
                pass
        # The focus tracker polls the foreground window and the updater has a
        # delayed first check; neither belongs to a detached bridge.
        # 焦点跟踪器会轮询前台窗口，更新器持有延迟的首检；两者都不属于已分离的桥。
        focus_tracker = getattr(self, "_focus_tracker", None)
        if focus_tracker is not None:
            try:
                focus_tracker.stop()
            except Exception:
                log.exception("bridge: focus tracker shutdown failed")
        updater = getattr(self, "updater", None)
        if updater is not None:
            try:
                updater.shutdown()
            except Exception:
                log.exception("bridge: updater shutdown failed")
        for name in ("hotkey", "tray"):
            service = getattr(self, name, None)
            if service is not None:
                try:
                    service.shutdown()
                except Exception:
                    log.exception("bridge: %s shutdown failed", name)
        watcher = getattr(self, "_scroll_watcher", None)
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:
                log.exception("bridge: the global wheel hook did not stop")
            self._scroll_watcher = None
        animator = getattr(self, "_animator", None)
        if animator is not None:
            animator.shutdown()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        # The QML window is about to go away; any later slot that touches it
        # (notably a drag-out during teardown) must not see a deleted pointer.
        # QML 窗口即将消失；之后任何触碰它的槽（尤其是退出期间的拖出）都不能看到已删除
        # 的指针。
        self._window = None

    @Slot("QVariant")
    def attach_window(self, window):
        # Give the tray a window, for its icon and for the toggle.
        #
        # Called by the QML root once it exists, because a `QSystemTrayIcon` built
        # from the application's icon alone is invisible on some platforms and the
        # window's icon is the one that is actually set.
        # 把窗口交给托盘，用于其图标与切换。
        #
        # 由 QML 根对象在存在后调用，因为仅由应用图标构建的 `QSystemTrayIcon` 在某些平台上
        # 不可见，而窗口的图标才是真正被设置的那个。
        tray = getattr(self, "tray", None)
        if tray is None:
            return
        tray._window = window
        if not tray.available:
            # Rebuild now that an icon may be available. The first attempt reported
            # unavailable precisely because there was no window to take one from.
            # 既然可能已有可用图标就重建。第一次尝试报告不可用，正是因为没有窗口可以取图标。
            tray._setup()
        tray.setTitle(self.tr("app_name") if hasattr(self, "tr") else "GIFManager")
        self._report_startup_hotkey()
        self._report_legacy_library()
        self._window = window
        self._install_alt_wheel_filter(window)
        self._install_text_paste_filter(window)
        self._install_focus_clear_filter(window)

        self._start_global_wheel()
        self._start_focus_tracker()
        self.trayChanged.emit()

    def _report_startup_hotkey(self):
        # Say it out loud when the startup registration was refused.
        #
        # A failure here used to be a log line only, so a user whose F10 was taken by
        # another program saw an application that simply did not respond to its
        # shortcut, with no hint that the shortcut was never registered. The status
        # bar cannot be used for it: the shell writes "ready" there right after this
        # call and clears it 1.5 s later, so the tray is the surface that survives.
        # 启动注册被拒绝时"说出来"。
        #
        # 这里失败过去只写一行日志，于是 F10 被其它程序占用的用户看到的只是一个对快捷键
        # 毫无反应的程序，且没有任何提示说明快捷键从未注册成功。状态栏不能用：外壳在这次
        # 调用之后立刻写入"就绪"、并在 1.5 秒后清空它，因此能存活下来的是托盘。
        hotkey = getattr(self, "hotkey", None)
        if hotkey is None or not hotkey.available or hotkey.registered:
            return
        if not hotkey.sequence:
            return
        message = self._t("hotkey_register_failed", sequence=hotkey.sequence,
                          reason=hotkey.reason)
        log.warning("bridge: %s", message)
        tray = getattr(self, "_tray", None)
        if tray is not None and tray.available:
            try:
                tray.showMessage(message, 6000)
                return
            except Exception:
                log.exception("bridge: the startup hotkey balloon failed")
        self._emit_status(message, STATUS_LONG_MS)

    def _report_legacy_library(self):
        # Tell the user, once, that a 1.0.6 library was brought over.
        #
        # The adoption happens before the window exists, so without this the only
        # evidence is a log line: a user whose library suddenly appears (or one whose
        # library did NOT appear) has no way to know why. The tray survives a hidden
        # window, which is where a first-run notice might otherwise be missed.
        # 一次性告知用户：1.0.6 的素材库已被带过来。
        #
        # 接收发生在窗口存在之前，因此没有这条提示时唯一证据是日志：素材库突然出现的用户
        # （或"没有"出现的用户）都无从知道原因。托盘在窗口隐藏时仍可见，而首次运行的提示
        # 否则可能被错过。
        if getattr(self._adapter.backend, "legacy_library_cancelled", False):
            # The user cancelled the first-run migration; say it will be retried,
            # so the empty library is not mistaken for a successful upgrade.
            # 用户取消了首次迁移；说明它会被重试，免得空素材库被误认为升级成功。
            self._emit_status(self._t("adoption_cancelled_notice"),
                              STATUS_LONG_MS)
            return
        source = str(getattr(self._adapter.backend, "legacy_library_source", "") or "")
        if not source:
            return
        message = self._t("legacy_library_imported", path=source)
        log.info("bridge: %s", message)
        tray = getattr(self, "_tray", None)
        if tray is not None and tray.available:
            try:
                tray.showMessage(message, 8000)
                return
            except Exception:
                log.exception("bridge: the legacy-library balloon failed")
        self._emit_status(message, STATUS_LONG_MS)

    @Slot(result=int)
    def clearLogs(self):
        # Delete the log files, as 1.0.6's settings offered.
        #
        # The function has existed in `logging_setup` all along; the QML front-end
        # simply never called it, so the only way to clear logs was the retired
        # Widgets shell.
        # 删除日志文件，正如 1.0.6 设置页提供的那样。
        #
        # `logging_setup` 里一直有该函数；QML 前端从未调用它，因此清除日志的唯一途径是
        # 已退役的 Widgets 外壳。
        from gifmanager.core import logging_setup

        try:
            removed = int(logging_setup.clear_logs())
        except Exception:
            log.exception("logs: clearing failed")
            removed = 0
        self._emit_status(self._t("logs_cleared", count=removed), STATUS_NORMAL_MS)
        return removed

    def _install_alt_wheel_filter(self, window):
        # Alt + wheel scales the cards, like the original grid's wheelEvent. It is
        # a WINDOW event filter rather than a QML WheelHandler because a handler
        # on a Flickable never saw a wheel event in practice; the filter sees
        # every wheel before the scene routes it, accepts only the Alt-modified
        # ones, and leaves ordinary scrolling untouched.
        # Alt + 滚轮缩放卡片，对应原版网格的 wheelEvent。用"窗口事件过滤器"而非 QML
        # 的 WheelHandler：实测 Flickable 上的处理器收不到滚轮事件；过滤器在场景路由
        # 之前看到每一次滚轮，只接受带 Alt 的，普通滚动不受影响。
        if window is None or self._alt_wheel_filter is not None:
            return
        from PySide6.QtCore import QEvent, QObject, Qt

        bridge = self

        class _Filter(QObject):
            def eventFilter(self, obj, event):
                if event.type() != QEvent.Type.Wheel:
                    return False
                # 只认本窗口的滚轮（设置窗口自己的滚轮不归网格管）。接收者可能是项
                # （有 window()）或窗口本身（window() 是场景根，不在本集内——用
                # `is not None` 兜底）。
                # Only wheels for OUR window. The receiver may be an item (which
                # has window()) or the window itself.
                receiver_window = getattr(obj, "window", None)
                if receiver_window is not None:
                    try:
                        owner = receiver_window()
                        if owner is not None and owner is not bridge._window:
                            return False
                    except RuntimeError:
                        return False
                # Ctrl OR Alt. `Ctrl` first, because that is the gesture people try: the report was
                # "按住 ctrl+滚轮可以调节卡片大小未生效", and the filter only accepted `AltModifier`,
                # so Ctrl returned False and the wheel went to the grid as an ordinary scroll.
                #
                # Alt is kept because it was the documented gesture before this; accepting both
                # costs
                # nothing and means the feature cannot silently die for a user who learned either
                # one.
                # Ctrl "或" Alt。优先 Ctrl，因为那是人们会先试的手势：用户报告"按住 ctrl+滚轮可以调节
                # 卡片大小未生效"，而过滤器只接受 `AltModifier`，于是 Ctrl 会返回 False、滚轮作为普通
                # 滚动交给网格。保留 Alt 是因为它此前是文档里的手势；两者都接受没有代价，且意味着学会了
                # 任一种的用户都不会遇到功能静默失效。
                modifiers = event.modifiers()
                if not (modifiers & Qt.ControlModifier) and not (modifiers & Qt.AltModifier):
                    return False
                delta = event.angleDelta().y()
                if delta:
                    bridge.adjustCardScale(1 if delta > 0 else -1)
                event.accept()
                return True

        self._alt_wheel_filter = _Filter(window)
        # Application-level, not window-level: Qt delivers wheel events to the
        # ITEM under the cursor, so a filter on the window never sees them. The
        # filter checks the receiver's window instead.
        # 装在应用级而非窗口级：Qt 把滚轮事件投递给光标下的"项"，窗口上的过滤器永远
        # 看不到；过滤器改为核对接收者所属的窗口。
        from PySide6.QtCore import QCoreApplication

        application = QCoreApplication.instance()
        if application is not None:
            application.installEventFilter(self._alt_wheel_filter)

    def _install_focus_clear_filter(self, window):
        # Clicking anywhere outside a focused text field ENDS that field's focus.
        #
        # # Why this is an application filter and not QML
        #
        # The rule is about every text field in the window - the search box, the group and
        # sticker dialogs,
        # the text-sticker editor - and it must fire before the clicked item handles the press,
        # because a
        # control that accepts the press would otherwise keep the old field focused. An
        # application-level
        # filter sees the press first and can answer "was this outside the focused field?"
        # without either
        # consuming the event or making every field know about every other.
        #
        # It returns False in EVERY case: the click must still reach whatever was clicked. Only
        # the focus is
        # taken away.
        # 点击聚焦文本框之外的任何地方，都会"结束"该文本框的焦点。
        #
        # # 为什么这是应用级过滤器而不是 QML
        #
        # 这条规则针对窗口中"每一个"文本框——搜索框、分组与贴纸对话框、文字贴纸编辑器——而且它必须在被点击
        # 的元素处理按下之前触发，否则一个接受按下的控件会让旧字段继续保持焦点。应用级过滤器先看到按下，
        # 并能回答"这次是否点在聚焦字段之外"，既不必消费事件，也不必让每个字段都知道其他字段。
        #
        # 它在"所有"情况下都返回 False：点击仍须到达被点击的东西，被拿走的只有焦点。
        if self._focus_clear_filter is not None:
            return
        from PySide6.QtCore import QCoreApplication, QEvent, QObject

        bridge = self

        class _Filter(QObject):
            def eventFilter(self, obj, event):
                if event.type() != QEvent.Type.MouseButtonPress:
                    return False
                # Only a window has an active focus item; anything else is not our business.
                # 只有窗口有活动焦点元素；其他对象与我们无关。
                if not hasattr(obj, "activeFocusItem"):
                    return False
                try:
                    focused = obj.activeFocusItem()
                except RuntimeError:
                    return False
                if focused is None or not _edits_text(focused):
                    return False
                try:
                    position = event.position()
                except Exception:
                    return False
                # A press on ANY editor keeps the focus where the new editor will take it.
                # 按在"任何"编辑器上时保留焦点，交给那个新编辑器接管。
                landed = _item_at(obj.contentItem(), position)
                if landed is not None and _edits_text(landed):
                    return False
                bounds = _field_bounds(focused)
                if bounds is not None and bounds.isVisible():
                    if bounds.contains(bounds.mapFromScene(position)):
                        return False
                # Clear the FOCUSED ITEM, not the root.
                #
                # `contentItem().forceActiveFocus()` was the first attempt and does not work:
                # the field is
                # inside its own focus scope and keeps active focus, so `activeFocusItem()`
                # still reported
                # the text field afterwards (measured). Setting `focus` false on the focused
                # item is what
                # actually returns active focus to the root item; if the editor sits inside a
                # control that
                # keeps focus itself, the parent chain is cleared as well.
                # 清空"被聚焦的元素"，而不是根元素。
                #
                # 第一次尝试的 `contentItem().forceActiveFocus()` 不生效：字段处在自己的焦点作用域里并保留
                # 活动焦点，于是事后 `activeFocusItem()` 仍报告那个文本框（已实测）。真正把活动焦点交还根元素
                # 的做法是给被聚焦元素设置 `focus` 为 false；若编辑器位于一个自己保留焦点的控件内部，则沿父链
                # 一并清除。
                try:
                    focused.setProperty("focus", False)
                except Exception:
                    return False
                remaining = obj.activeFocusItem()
                node = remaining.parentItem() if remaining is not None else None
                while node is not None:
                    try:
                        if node.property("focus") is not None:
                            node.setProperty("focus", False)
                            break
                    except Exception:
                        break
                    node = node.parentItem()
                return False

        def _edits_text(item):
            # True for something that edits text rather than merely having a `text` property.
            #
            # `text` alone is not enough: a Label and a Button have one too, and clearing focus
            # because the
            # focus landed on a label would be backwards.
            # 对"编辑文字"的东西为真，而不是仅仅拥有 `text` 属性。
            #
            # 单看 `text` 不够：Label 与 Button 也有，而因为焦点落在标签上就去清空焦点是反的。
            try:
                name = item.metaObject().className()
            except RuntimeError:
                return False
            return any(token in name for token in (
                "TextInput", "TextEdit", "TextField", "TextArea", "SpinBox"))

        def _item_at(root, position):
            # The deepest VISIBLE item under a scene position, or None.
            #
            # `childAt` only looks at immediate children, and the item that matters (the editor
            # inside a
            # field) is a grandchild, so the walk is explicit.
            # 场景坐标下最深的"可见"元素；没有则为 None。
            #
            # `childAt` 只看直接子项，而真正要紧的元素（字段内部的编辑器）是孙项，因此这里显式递归。
            try:
                children = root.childItems()
            except RuntimeError:
                return None
            for child in reversed(children):
                if not child.isVisible():
                    continue
                try:
                    local = child.mapFromScene(position)
                except RuntimeError:
                    continue
                if child.contains(local):
                    deeper = _item_at(child, position)
                    return deeper if deeper is not None else child
            return None

        def _field_bounds(item):
            # The enclosing text-field CONTROL, so the padding around the editor counts as "inside".
            # 外层文本框"控件"，使编辑器四周的内边距也算"在内部"。
            node = item
            while node is not None:
                try:
                    name = node.metaObject().className()
                except RuntimeError:
                    return None
                if any(token in name for token in ("TextField", "TextArea", "SpinBox")):
                    return node
                node = node.parentItem()
            return item

        self._focus_clear_filter = _Filter(window)
        application = QCoreApplication.instance()
        if application is not None:
            application.installEventFilter(self._focus_clear_filter)

    def _install_text_paste_filter(self, window):
        # Ctrl+V inside a text group turns every clipboard line into one text
        # sticker - the original project's fastest way to fill a kaomoji group.
        # Ctrl+C on the same filter copies the selected sticker.
        #
        # # Why an application filter rather than a QML `Shortcut`
        #
        # A window-scope `Shortcut` fires even while a text field has focus, so
        # pasting a phrase into the search box would ALSO create stickers behind the
        # dialog - and copying text out of a field would copy a sticker instead. The
        # filter runs before the scene gets the key, can see which item holds focus,
        # and steps aside when that item edits text.
        # 在文字分组里按 Ctrl+V，把剪贴板的每一行变成一条文字贴纸——原项目填充颜文字分组的
        # 最快方式。Ctrl+C 也走同一个过滤器，用于复制选中的贴纸。
        #
        # # 为什么用应用级过滤器而不是 QML 的 `Shortcut`
        #
        # 窗口级 `Shortcut` 在文本框持有焦点时也会触发，于是往搜索框里粘贴一句话会"同时"在
        # 对话框背后创建贴纸——而从字段里复制文字会变成复制贴纸。过滤器在场景拿到按键之前
        # 运行，能看到哪个元素持有焦点，并在该元素编辑文本时让路。
        if self._paste_filter is not None:
            return
        from PySide6.QtCore import QCoreApplication, QEvent, QObject
        from PySide6.QtGui import QKeySequence

        bridge = self

        class _Filter(QObject):
            def eventFilter(self, obj, event):
                if event.type() != QEvent.Type.KeyPress:
                    return False
                try:
                    pasting = event.matches(QKeySequence.StandardKey.Paste)
                    copying = event.matches(QKeySequence.StandardKey.Copy)
                except Exception:
                    return False
                if not pasting and not copying:
                    return False
                if bridge._window is None:
                    return False
                if bridge._active_text_editor():
                    return False
                if pasting:
                    return bridge.pasteTextStickers()
                bridge.copySelectionRequested()
                return True

        self._paste_filter = _Filter(window)
        application = QCoreApplication.instance()
        if application is not None:
            application.installEventFilter(self._paste_filter)

    def _active_text_editor(self):
        # True when the focused item is something that edits text, in which case
        # Ctrl+V belongs to it and not to the sticker library.
        # 当持有焦点的元素是一个文本编辑器时为 True；此时 Ctrl+V 属于它，而不属于贴纸库。
        window = self._window
        if window is None:
            return False
        try:
            item = window.activeFocusItem()
        except RuntimeError:
            return False
        if item is None:
            return False
        # Class-name whitelist, NOT "has a `text` property": QML `Button` and `Label`
        # have `text` too, and buttons take active focus on click (StrongFocus), so the
        # property test reported "editing text" after any toolbar click - which made
        # the application-level filter swallow Ctrl+C (copy selected sticker) and
        # Ctrl+V (paste stickers) for the rest of the session. The class list is the
        # same one `_edits_text` already uses.
        # 用类名白名单，而不是"有 `text` 属性"：QML 的 `Button` 与 `Label` 也有 `text`，
        # 而按钮在点击时会取得活动焦点（StrongFocus），因此该属性判断会在任何一次工具栏点击
        # 之后报告"正在编辑文本"——应用级过滤器于是会把 Ctrl+C（复制选中贴纸）与 Ctrl+V
        # （粘贴贴纸）吞掉，直到本次会话结束。类名表沿用 `_edits_text` 已经使用的那一份。
        node = item
        while node is not None:
            try:
                name = node.metaObject().className()
            except RuntimeError:
                return False
            if any(token in name for token in (
                    "TextInput", "TextEdit", "TextField", "TextArea", "SpinBox")):
                return True
            try:
                node = node.parentItem()
            except (RuntimeError, AttributeError):
                return False
        return False

    def _start_global_wheel(self):
        # Alt+wheel over ANOTHER application's window, which is where a tray tool is
        # most often used: the original project listened through a low-level mouse hook
        # and the QML rewrite had reduced it to "only while the pointer is over our
        # window". The platform's scroll service is that hook.
        # 在"别的"窗口上按 Alt+滚轮——那正是托盘工具最常被使用的地方：原项目通过低级
        # 鼠标钩子监听，而 QML 重写把它缩减成了"仅当指针在本窗口上"。平台的 scroll 服务
        # 就是这个钩子。
        if self._scroll_watcher is not None:
            return
        try:
            from gifmanager import platform as platform_layer

            watcher = platform_layer.scroll()
        except Exception:
            log.exception("wheel: cannot resolve the global scroll service")
            return
        start = getattr(watcher, "start", None)
        if not callable(start) or not getattr(watcher, "available", False):
            return
        try:
            started = bool(start(self._on_global_wheel))
        except Exception:
            log.exception("wheel: the global hook could not be installed")
            return
        if started:
            self._scroll_watcher = watcher
            log.info("wheel: global Alt+wheel active")

    def _on_global_wheel(self, delta, horizontal):
        # Runs on the hook's own thread: forward, never touch QML from here.
        # 在钩子自身的线程上运行：只转发，绝不可在此触碰 QML。
        try:
            self.globalWheel.emit(int(delta), bool(horizontal))
        except RuntimeError:
            # The bridge was destroyed while the hook was still installed.
            # 钩子仍在安装时桥已被销毁。
            pass

    def _apply_global_wheel(self, delta, horizontal):
        # GUI thread. Horizontal wheel events carry no useful scale step.
        #
        # The window's own Alt+wheel is handled by `_install_alt_wheel_filter`, and the
        # low-level hook ALSO sees that event - so an event whose active window is ours
        # is skipped here to avoid a double step.
        # GUI 线程。横向滚轮没有可用的缩放步进。
        #
        # 本窗口自己的 Alt+滚轮由 `_install_alt_wheel_filter` 处理，而低级钩子"也"会看到
        # 该事件——因此活动窗口是本窗口时在此跳过，避免双倍步进。
        if horizontal or not delta:
            return
        window = self._window
        if window is None or not window.isVisible():
            return
        try:
            # `QGuiApplication` has NO `activeWindow` (that is a QApplication/Widgets
            # API). Asking for it raised AttributeError on every global wheel notch -
            # an exception per event, and the zoom never happened. `focusWindow()`
            # is the QGuiApplication spelling of "the window that has keyboard
            # focus", which is exactly the window this check needs.
            # `QGuiApplication` "没有" `activeWindow`（那是 QApplication/Widgets 的
            # API）。每次全局滚轮都因它抛 AttributeError——每个事件一个异常，而缩放从未
            # 发生。`focusWindow()` 才是 QGuiApplication 里"持有键盘焦点的窗口"的说法，
            # 正是本判断需要的窗口。
            focused = QGuiApplication.focusWindow()
        except RuntimeError:
            return
        if focused is window:
            return
        self.adjustCardScale(1 if delta > 0 else -1)

    @Slot(result=bool)
    def pasteTextStickers(self):
        # Turn the clipboard's lines into text stickers in the CURRENT text group.
        #
        # Returns True only when the key was handled, so the caller can let an
        # ordinary paste through otherwise. Duplicates are counted, not treated as
        # errors: pasting the same block twice is a normal thing to do by accident.
        # 把剪贴板的各行变成"当前"文字分组里的文字贴纸。
        #
        # 仅在按键被处理时返回 True，使调用方否则可以让普通粘贴通过。重复项计数而不视为
        # 错误：把同一段文字粘两次是正常的手滑。
        group_id = self._groups.currentId
        if group_id < 0:
            return False
        store = self._adapter.backend.store
        group = store.get_group(group_id)
        if group is None or group.get("type") != "text":
            return False
        text = QGuiApplication.clipboard().text() or ""
        if not text.strip():
            return False
        # `os.linesep` and every other terminator: `splitlines` is the one splitter
        # that treats CRLF, LF and CR alike, which matters for text copied from
        # Windows applications into a clipboard shared with other systems.
        # 用 `splitlines` 处理所有换行符：它是唯一把 CRLF、LF、CR 同等对待的拆分方式，这对
        # 从 Windows 应用复制、并与其它系统共享的剪贴板很重要。
        lines = [line.strip() for line in text.splitlines()]
        lines = [line for line in lines if line]
        if not lines:
            return False

        # One transaction for the whole paste: per-line `add_text_emoji` committed
        # each line separately (a WAL fsync per line), so pasting 200 lines meant 200
        # commits on the GUI thread.
        # 整次粘贴用一个事务：逐行 `add_text_emoji` 每行单独提交（每行一次 WAL fsync），
        # 因此粘贴 200 行意味着 GUI 线程上 200 次提交。
        created, duplicated = store.add_text_emojis(group_id, lines)
        if created <= 0:
            self._emit_status(self.tr("text_duplicate"), STATUS_NORMAL_MS)
            return True
        self._adapter.notify_library_changed()
        message = self._t("pasted_to", group=str(group.get("name") or ""))
        skipped = duplicated
        if skipped > 0:
            message += " " + self._t("import_skip_dup", count=skipped)
        self._emit_status(message, STATUS_NORMAL_MS)
        return True

    def apply_theme_palette(self):
        # Push the theme's colours into the Qt application PALETTE.
        #
        # # Why a palette when every control is already styled in QML
        #
        # Two kinds of control are drawn by `QtQuick.Controls.Basic` itself and cannot be styled
        # without replacing the whole style: `ToolTip` (only reachable through attached properties,
        # which offer no way to swap its background) and anything else created internally, such as
        # the popups of a `Dialog`. Both read `QPalette`, so setting the application palette is the
        # only lever that reaches them.
        #
        # The reported symptom was a tooltip with a WHITE border and black-looking text that matched
        # neither theme: the controls fell back to the default palette, whose `Light`/`Mid` roles
        # are
        # near-white.
        #
        # `ToolTipBase`/`ToolTipText` are set explicitly because those are the roles Basic's tooltip
        # actually reads; setting only the generic roles left its border untinted.
        #
        # 把主题颜色推入 Qt 的"应用调色板"。
        #
        # # 既然所有控件都在 QML 里着色了，为什么还要调色板
        #
        # 有两类控件由 `QtQuick.Controls.Basic` 自身绘制、且不替换整个样式就无法着色：`ToolTip`
        #（只能通过附加属性触达，而附加属性没有替换其背景的入口）以及内部创建的部件，例如 `Dialog` 的
        # 弹出层。两者都读 `QPalette`，因此设置应用调色板是唯一能触达它们的杠杆。
        #
        # 用户报告的症状是提示框有"白色边框"、文字发黑，与两套主题都不匹配：控件回退到了默认调色板，
        # 而它的 `Light`/`Mid` 角色接近白色。
        #
        # 显式设置 `ToolTipBase`/`ToolTipText`，因为那才是 Basic 的提示框真正读取的角色；只设通用角色
        # 会留下一条未着色的边框。
        try:
            from PySide6.QtGui import QColor, QGuiApplication, QPalette

            app = QGuiApplication.instance()
            if app is None:
                return
            theme = getattr(self, "_theme", None)
            if theme is None:
                return
            colours = theme.uiColors
            window = QColor(theme.window)
            surface = QColor(theme.surface)
            text = QColor(theme.text)
            muted = QColor(theme.textMuted)
            border = QColor(colours.get("borderStrong", theme.border))
            border_soft = QColor(colours.get("border", theme.border))
            accent = QColor(colours.get("selected", theme.accent))
            accent_text = QColor(colours.get("selectedForeground", theme.accentText))

            palette = QPalette()
            for role, colour in (
                (QPalette.ColorRole.Window, window),
                (QPalette.ColorRole.Button, surface),
                (QPalette.ColorRole.Base, surface),
                (QPalette.ColorRole.AlternateBase, QColor(theme.surfaceAlt)),
                (QPalette.ColorRole.WindowText, text),
                (QPalette.ColorRole.ButtonText, text),
                (QPalette.ColorRole.Text, text),
                (QPalette.ColorRole.PlaceholderText, muted),
                (QPalette.ColorRole.ToolTipBase, surface),
                (QPalette.ColorRole.ToolTipText, text),
                (QPalette.ColorRole.Highlight, accent),
                (QPalette.ColorRole.HighlightedText, accent_text),
                (QPalette.ColorRole.Light, border_soft),
                (QPalette.ColorRole.Midlight, border_soft),
                (QPalette.ColorRole.Mid, border),
                (QPalette.ColorRole.Dark, border),
                (QPalette.ColorRole.Shadow, border),
            ):
                palette.setColor(role, colour)
            app.setPalette(palette)
            log.debug("theme: application palette applied")
        except Exception:
            log.exception("theme: applying the application palette failed")

    @Slot("QVariant")
    def applyWindowEffects(self, window):
        # Platform window dressing: DWM rounded corners on Windows. The original
        # project applied this from `showEvent`; here the QML root calls it once the
        # window exists. A platform without the service is a no-op, not an error.
        # 平台窗口修饰：Windows 上的 DWM 圆角。原项目在 `showEvent` 中应用；这里由 QML
        # 根对象在窗口存在后调用。没有该服务的平台是空操作，不是错误。
        if window is None:
            return
        try:
            from gifmanager import platform as platform_layer

            service = platform_layer.window()
            window_id = int(window.winId())
            if window_id:
                service.apply_rounded_corners(window_id)
        except Exception:
            log.exception("bridge: apply window effects failed")

    # ---- window geometry / 窗口几何 --------------------------------------
    #
    # Front-end session state: it lives in QSettings, not in the settings schema,
    # because the schema is user preference while a geometry is a per-session
    # fact. The original project used the same QSettings identity, so its saved
    # geometry is honoured.
    # 前端会话状态：存于 QSettings 而非设置 schema，因为 schema 是用户偏好而几何是
    # 会话事实。原项目使用同一 QSettings 标识，因此它保存的几何会被尊重。

    @Slot(result="QVariantMap")
    def loadWindowGeometry(self):
        from PySide6.QtCore import QSettings

        settings = QSettings(SESSION_ORGANIZATION, SESSION_APPLICATION)
        geometry = settings.value("window_geometry_qml", {})
        if not isinstance(geometry, dict):
            return {}
        return geometry

    @Slot("QVariantMap")
    def saveWindowGeometry(self, geometry):
        from PySide6.QtCore import QSettings

        settings = QSettings(SESSION_ORGANIZATION, SESSION_APPLICATION)
        settings.setValue("window_geometry_qml", dict(geometry or {}))
        # Flush NOW rather than whenever the object happens to be garbage collected. A window
        # that is shut
        # by killing the process would otherwise lose the last write, and this is a value that
        # is only
        # written at the moment of exit - the worst possible time to rely on a destructor.
        # 立刻刷盘，而不是等对象被垃圾回收时。被杀死进程关掉的窗口否则会丢掉最后一次写入，而这个值恰好在
        # "退出那一刻"才写——最不适合依赖析构函数的时机。
        settings.sync()

    @Property(bool, notify=settingsChanged)
    def alwaysOnTop(self):
        # The window-stays-on-top state, live: the shell watches this property's
        # notify and re-applies its flags the moment the row changes, so the
        # toggle acts on the running window rather than the next launch.
        # 窗口置顶状态，实时生效：外壳监视此属性的 notify，行变更即刻重设标志，
        # 开关作用于运行中的窗口而非下次启动。
        return bool(getattr(self._adapter.settings, "always_on_top", False))

    # ---- focus tracking for auto-paste / 自动粘贴的焦点跟踪 ---------------

    def _start_focus_tracker(self):
        # Poll the foreground window and remember the last one that is NOT ours.
        # Ported from the original project's FocusGuard: a click on a sticker must
        # paste into the chat window the user was typing in, which means handing
        # focus back to it once, on send.
        # 轮询前台窗口并记住最近一个"不属于本进程"的窗口。自原项目的 FocusGuard 移植：
        # 点击贴纸必须把表情粘贴进用户正在输入的聊天窗口，这要求发送时一次性把焦点
        # 还给它。
        if self._focus_tracker is not None or not self.canAutoSend():
            return
        from gifmanager.frontend.qml.services import FocusTracker

        self._focus_tracker = FocusTracker(self, parent=self)
        self._focus_tracker.start()

    @Slot(result=bool)
    def canAutoSend(self):
        return bool(self._adapter.backend.can_auto_send())

    def _focus_target(self):
        # The remembered chat window, or 0 when none was seen yet.
        # 被记住的聊天窗口；尚未观测到时为 0。
        if self._focus_tracker is None:
            return 0
        return self._focus_tracker.target()

    def _paste_into_chat(self):
        # Deliver Ctrl+V to the remembered chat window, bringing it forward once.
        # Falls back to a foreground paste when no target was ever seen. Returns
        # the delivery result map from the backend.
        # 向被记住的聊天窗口投递 Ctrl+V，先把它带回前台一次。从未观测到目标时回退为
        # 向前台粘贴。返回后端的投递结果映射。
        target = self._focus_target()
        manager = 0
        if self._window is not None:
            try:
                manager = int(self._window.winId())
            except Exception:
                manager = 0
        if target and target != manager:
            input_backend = self._adapter.backend.input_backend()
            if getattr(input_backend, "available", False):
                input_backend.bring_to_front(target)
        return self._adapter.backend.auto_send_after(60)


    @Slot(result=bool)
    def trayAvailable(self):
        tray = getattr(self, "tray", None)
        return bool(tray is not None and tray.available)

    @Slot(result=str)
    def trayUnavailableReason(self):
        tray = getattr(self, "tray", None)
        return "" if tray is None else tray.unavailableReason

    @Slot(result=bool)
    def hotkeyAvailable(self):
        hotkey = getattr(self, "hotkey", None)
        return bool(hotkey is not None and hotkey.available)

    @Slot(result=bool)
    def hotkeyRegistered(self):
        hotkey = getattr(self, "hotkey", None)
        return bool(hotkey is not None and hotkey.registered)

    @Slot(result=str)
    def hotkeyReason(self):
        hotkey = getattr(self, "hotkey", None)
        return "" if hotkey is None else hotkey.reason

    @Slot(result=bool)
    def reapplyHotkey(self):
        # Re-register after the hotkey setting changed.
        #
        # Called from the settings path rather than read on every change, because
        # registration touches the operating system and a failed registration must be
        # reportable.
        #
        # A rejected combination is rolled back in the SETTINGS too: the field commits
        # immediately, so by the time registration fails the file already holds a
        # shortcut that does not work - and the next launch would fail to register it
        # again. The value that is actually registered goes back into the file, which
        # is the only state the application can honestly claim.
        # 热键设置变更后重新注册。
        #
        # 从设置路径调用而不是在每次变更时读取，因为注册会触碰操作系统，而失败的注册必须可被
        # 报告。
        #
        # 被拒绝的组合在"设置"里也会回滚：该字段是立即提交的，因此注册失败时文件里已经存着
        # 一个不能用的快捷键——下次启动还会再次注册失败。实际注册着的那个值会被写回文件，
        # 而那是本应用唯一能诚实宣称的状态。
        hotkey = getattr(self, "hotkey", None)
        if hotkey is None:
            return False
        previous = hotkey.appliedStorage()
        ok = hotkey.reload()
        if not ok and hotkey.available and hotkey.sequence:
            current = schema.to_mapping(self._adapter.settings).get("hotkey")
            if previous and previous.get("key") and previous != current:
                self._settings_model.commitValue("hotkey", previous)
            self._emit_status(
                self._t("hotkey_register_failed", sequence=hotkey.sequence,
                        reason=hotkey.reason),
                STATUS_LONG_MS)
        elif ok:
            self._emit_status(
                self._t("hotkey_registered", sequence=hotkey.sequence),
                STATUS_BRIEF_MS)
        return ok

    # ---- backend notifications / 后端通知 --------------------------------

    # ---- window and tray plumbing / 窗口与托盘接线 -----------------------
    #
    # These are what the tray and the global hotkey ask for. Emitting a signal rather
    # than reaching into the window keeps this bridge free of any knowledge about the
    # QML scene — the same reason the shell gets a `View` protocol instead of the
    # window.
    # 这些是托盘与全局热键所请求的动作。发出信号而不是伸手进窗口，使本桥不持有任何关于 QML
    # 场景的知识——与外壳得到 `View` 协议而非窗口本身是同一个理由。
    toggleWindowRequested = Signal()
    # Separate from the toggle, because a compositor key binding that says "show" must
    # work while the window is already visible; a toggle would hide it instead.
    # 与切换分开，因为一条写着"显示"的合成器键绑定必须在窗口已可见时也有效；切换会改为隐藏它。
    showWindowRequested = Signal()
    hideWindowRequested = Signal()
    openSettingsRequested = Signal()

    # Hotkey capture, for the settings window's shortcut field.
    #
    # `hotkeyCaptured(field, text)` carries the STORED value so the field can display exactly what
    # was
    # recorded instead of re-deriving it; `hotkeyCaptureEnded` lets the field drop its armed styling
    # whether the capture succeeded, was cancelled with Escape, or ended because the window was
    # closed
    # mid-capture.
    # 热键捕获，供设置窗口的快捷键字段使用。
    #
    # `hotkeyCaptured(field, text)` 携带"已存储"的值，使字段显示实际记录的内容而不是重新推导；
    # `hotkeyCaptureEnded` 让字段撤掉"已就绪"样式——无论捕获成功、被 Escape 取消，还是因为窗口在
    # 捕获中途关闭而结束。
    hotkeyCaptured = Signal(str, str)
    hotkeyCaptureEnded = Signal()

    @Slot()
    def copySelectionRequested(self):
        # The tray's "copy" entry.
        #
        # It copies the FIRST selected sticker, or the first in the visible list when
        # nothing is selected. Falling back to the list rather than doing nothing is
        # deliberate: the tray is used while the window is hidden, so "nothing is
        # selected" is the normal state, and a menu entry that silently does nothing
        # is worse than one that copies the obvious candidate.
        # 托盘的"复制"条目。
        #
        # 它复制第一个被选中的贴纸；没有选中项时复制可见列表的第一张。回退到列表而不是什么都不做
        # 是刻意的：托盘是在窗口隐藏时使用的，因此"没有选中项"是常态，而一个静默无效的菜单条目
        # 比一个复制显而易见的候选者更糟。
        ids = self._stickers.selectedIds()
        if not ids:
            index = self._stickers.index(0, 0)
            if not index.isValid():
                self._emit_status(self.tr("nothing_to_copy"), STATUS_NORMAL_MS)
                return
            ids = [self._stickers.data(index, self._stickers.IdRole)]
        self.copySticker(int(ids[0]))

    def _on_backend_change(self, kind, payload):
        # Runs on whichever thread mutated the backend. QML must not be touched
        # from a worker thread, so the signal is emitted and Qt queues it to the
        # thread the bridge lives on.
        # 在改动后端的那个线程上运行。绝不可从工作线程触碰 QML，因此这里发出信号，由 Qt
        # 把它排队到本桥所在的线程。
        if kind == "library":
            self.libraryChanged.emit()
        elif kind == "settings":
            fields = list(payload or ())
            self.settingsChanged.emit(fields)
            # Side effects that used to need a restart, applied the moment the
            # committed settings carry them:
            # 曾需重启才生效的副作用，在提交的设置携带它们的那一刻应用：
            if "theme" in fields:
                # Read the theme from the ADAPTER, not from the bridge's captured settings object.
                #
                # `Backend.apply_settings` REPLACES `self.settings` with a new `AppSettings` built
                # from the merged mapping. `ThemeBridge` was constructed with `adapter.settings`,
                # i.e.
                # the instance that existed at startup, so `refresh()` kept reading the OLD object
                # and
                # saw the old theme - the settings window's 外观 switch therefore appeared to do
                # nothing at all, and only a restart applied it.
                #
                # `set_theme` with the CURRENT value is the fix: it is the same call `run_with`
                # makes
                # at startup, so the two paths cannot diverge again.
                # 从"适配器"读取主题，而不是从本桥构造时捕获的设置对象。
                #
                # `Backend.apply_settings` 会用由合并映射构建的"新" `AppSettings` 替换
                # `self.settings`。而 `ThemeBridge` 是用 `adapter.settings`（也就是启动时存在的那个
                # 实例）构造的，因此 `refresh()` 一直在读"旧"对象、看到旧主题——设置窗口的"外观"
                # 开关看起来毫无作用，只有重启才生效。
                #
                # 用"当前"值调用 `set_theme` 就是修复：它与 `run_with` 在启动时做的是同一个调用，
                # 因此两条路径不会再分叉。
                self._theme.set_theme(self._adapter.settings.theme)
                # The palette must follow the theme, or Basic-drawn controls
                # (tooltips, dialog internals) keep the previous one.
                # 调色板必须跟随主题，否则 Basic 绘制的控件（提示框、对话框内部件）
                # 会保留上一套。
                self.apply_theme_palette()
            if "hotkey" in fields:
                # Re-register the global shortcut the moment it is committed.
                #
                # `reapplyHotkey` existed but NOTHING called it, so a changed shortcut was written
                # to
                # the settings file and then ignored for the rest of the session: the old key kept
                # working (it was still the one registered) and the new one never did, which reads
                # as
                # "changing the hotkey has no effect". Applying it here is the missing link.
                # 在提交的那一刻重新注册全局快捷键。
                #
                # `reapplyHotkey` 存在，却"没有任何地方"调用它，因此改动后的快捷键被写进设置文件后在本
                # 次会话里被忽略：旧键继续有效（注册的仍是它），新键永不生效，读起来就是"改快捷键没用"。
                # 在此应用它就是缺失的那一环。
                self.reapplyHotkey()
            if "auto_update" in fields:
                # The automatic check follows the switch from now on: turning it on
                # schedules the first check, turning it off cancels a pending one.
                # 自动检查从此跟随该开关：打开会安排首次检查，关闭会取消待定的检查。
                updater = getattr(self, "updater", None)
                if updater is not None:
                    updater.apply_auto_update_setting()
            if "language" in fields:
                self._adapter.set_language(self._adapter.settings.language)
            # `_apply_animation_settings` pushes the render-mode cap into the animator.
            #
            # It was called ONLY from `__init__`, so `gif_render_mode` and
            # `gif_render_count` were read once at startup and never again: the animator kept
            # the cap it was born with, and the settings page's "同时渲染表情数" control
            # therefore had no effect at all — including a value of 0, which is supposed to
            # turn every animation into a still.
            #
            # Applied on ANY settings change rather than only when those two fields are named,
            # because the field list is assembled by a different layer and a missed name would
            # silently restore this bug. The call is cheap: it reads two values and assigns
            # two attributes.
            # `_apply_animation_settings` 把渲染模式上限推入动画器。
            #
            # 它"只"在 `__init__` 中被调用，因此 `gif_render_mode` 与 `gif_render_count` 在启动时
            # 被读取一次、之后再也不读：动画器一直持有它出生时那个上限，于是设置页的"同时渲染表情数"
            # 控件完全无效——包括取值为 0 的情况，那本应把所有动画变成静态图。
            #
            # 在"任何"设置变更时应用，而不是只在点名那两个字段时，因为字段列表由另一个层组装，
            # 漏掉一个名字会静默恢复这个缺陷。该调用很廉价：读两个取值、赋两个属性。
            self._apply_animation_settings()
        # A "language" notification is NOT handled here. `adapter.language_changed`
        # is connected to `_on_language_changed`, and the adapter subscribes to the
        # same backend notification - so handling it here as well ran
        # `_apply_language_change` TWICE per switch: the epoch advanced twice, the
        # settings model retranslated twice and the group list reloaded twice
        # (measured). One notification, one path.
        # 这里"不"处理 "language" 通知。`adapter.language_changed` 已连到
        # `_on_language_changed`，而适配器订阅的正是同一条后端通知——因此这里也处理会让每次
        # 语言切换执行 `_apply_language_change` "两次"：纪元加二、设置模型重翻译两次、分组
        # 列表重载两次（实测）。一条通知只走一条路径。

    def _on_library_changed(self):
        # Tell the front-end to remember its scroll offset BEFORE anything is replaced.
        # 在替换任何东西之前，请前端记住滚动偏移。
        self.libraryAboutToChange.emit()
        self._groups.reload()
        self._reload_stickers()

    def _on_convert_finished(self, report):
        # A conversion rewrote rows (filename, hashes) and possibly deleted
        # duplicates, so the grid and the group counts must be reloaded before the
        # summary is shown - otherwise the status line describes a view that no
        # longer matches the database.
        # 转换改写了行（文件名、哈希），并可能删除了重复项，因此必须先重载网格与分组计数
        # 再显示摘要——否则状态栏描述的视图已与数据库不一致。
        self._on_library_changed()
        reason = str(report.get("reason", ""))
        converted = int(report.get("converted", 0))
        failed = int(report.get("failed", 0))
        deduped = int(report.get("deduped", 0))
        if reason == "cancelled":
            message = self._t("convert_cancelled", converted=converted)
        elif reason == "empty":
            message = self._t("convert_empty")
        else:
            message = self._t("convert_done", converted=converted,
                              failed=failed, deduped=deduped)
        self._emit_status(message, STATUS_LONG_MS)

    def _schedule_import_refresh(self):
        # Coalesce the thumbnail-list refresh during an import.
        #
        # `ImportService` reports one chunk per FOUR files, and each report used to
        # trigger `groups.reload()` + a full sticker-model reset for the current
        # group: importing 1000 files meant 250 `beginResetModel` cycles, each
        # destroying and rebuilding every delegate, re-running the preview requests
        # and dropping all animation registrations. Measured: 100 files caused 26
        # full reloads. A single-shot timer at 200 ms caps that at a handful per
        # second; the final `_on_import_finished` still performs one exact reload.
        # 合并导入期间的列表刷新。
        #
        # `ImportService` 每"四"个文件报告一块，而每次报告过去都会触发 `groups.reload()` 加
        # 当前分组的整模重置：导入 1000 个文件意味着 250 轮 `beginResetModel`，每轮都销毁并
        # 重建全部委托、重跑预览请求、丢弃所有动画注册。实测 100 个文件造成 26 次整模重载。
        # 200 毫秒的单次定时器把它限制到每秒少数几次；最后的 `_on_import_finished` 仍会做一次
        # 精确重载。
        if self._import_refresh_timer is None:
            from PySide6.QtCore import QTimer

            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(200)
            timer.timeout.connect(self._on_import_refresh_timeout)
            self._import_refresh_timer = timer
        self._import_refresh_timer.start()

    def _on_import_refresh_timeout(self):
        self._groups.reload()
        self._reload_stickers()

    def _on_import_chunk(self, _count):
        # Refresh on a throttle instead of once per four-file chunk; see
        # `_schedule_import_refresh`.
        # 按节流刷新，而不是每个"四文件"块刷新一次；见 `_schedule_import_refresh`。
        self._schedule_import_refresh()

    def _on_import_finished(self, report):
        # Report the outcome through the status line, then reload.
        #
        # The reload is what makes the new stickers appear: an import mutates the
        # store without going through the bridge, so nothing else would notice.
        # 把结果经状态行报告，然后重新加载。
        #
        # 重新加载才是让新贴纸出现的原因：导入直接改动存储层而不经过桥，因此没有别的机制会
        # 注意到它。
        if self._import_refresh_timer is not None:
            # The exact reload below supersedes any throttled one still pending.
            # 下面的精确重载会取代任何仍在等待的节流刷新。
            self._import_refresh_timer.stop()
        self._groups.reload()
        # Order the batch BEFORE the model is read, so the reload already shows the
        # new cards where they belong: newest first, or in the global sort order.
        # 在读取模型"之前"排好这批卡片，使重载后新卡已经在其应在的位置：最新的在前，或按
        # 全局排序顺序。
        self._order_imported_batch(report)
        self._reload_stickers()
        parts = []
        if report.get("imported"):
            parts.append(self._t("import_imported", count=report["imported"]))
        if report.get("skipped"):
            parts.append(self._t("import_skipped", count=report["skipped"]))
        if report.get("rejected"):
            parts.append(self._t("import_rejected", count=report["rejected"]))
        if report.get("cancelled"):
            parts.append(self.tr("import_cancelled"))
        for error in report.get("errors", ()):
            parts.append(error)
        message = self.tr("import_nothing_new") if not parts else "; ".join(parts)
        self._emit_status(message, STATUS_LONG_MS)

    def _order_imported_batch(self, report):
        # Put a finished import's cards where the user expects them.
        #
        # Two behaviours, one setting: with global sorting on, the whole group is
        # re-sorted by the chosen key (the setting's own warning says manual order
        # will be overridden); with it off, only the new batch moves to the top and
        # everything already placed keeps its position.
        # 把已完成的导入放到用户预期的位置。
        #
        # 两种行为、一个设置：全局排序开启时，整个分组按所选依据重排（该设置自己的提示已经
        # 说明手动顺序会被覆盖）；关闭时只把新批次移到顶部，已放置的卡片保持原位。
        group_id = int(report.get("groupId") or -1)
        imported = int(report.get("imported") or 0)
        if group_id < 0 or imported <= 0:
            return
        store = self._adapter.backend.store
        try:
            if self._adapter.settings.global_sort_enabled:
                self._apply_global_sort(group_id)
            else:
                store.prepend_latest_imports(group_id, imported)
        except Exception:
            log.exception("import: ordering the batch in group %s failed", group_id)

    def _apply_global_sort(self, group_id):
        # Sort one group by the stored global-sort preference. Returns the number of
        # cards rewritten, or 0 when the setting is off.
        # 按存储的全局排序偏好排序一个分组。返回重写的卡片数；设置为关闭时返回 0。
        settings = self._adapter.settings
        if not settings.global_sort_enabled:
            return 0
        return self._adapter.backend.store.sort_group_emojis(
            group_id, by=settings.global_sort_by,
            desc=bool(settings.global_sort_desc))

    def _global_sort_after_use(self, row):
        # With "sort by usage frequency" enabled, sending a sticker changes the order
        # it belongs in. Only that key re-sorts on use: re-sorting by name or time on
        # every click would rewrite a large group for no visible change.
        # 启用"按使用频率排序"时，发送一张贴纸会改变它应在的顺序。只有该依据会在使用后重排：
        # 每次点击都按名称或时间重排会为一次不可见的变化重写一个大分组。
        settings = self._adapter.settings
        if not settings.global_sort_enabled or settings.global_sort_by != "freq":
            return
        group_id = int((row or {}).get("group_id") or -1)
        if group_id < 0:
            return
        try:
            self._apply_global_sort(group_id)
        except Exception:
            log.exception("sort: the usage-frequency order failed")

    @Slot(str, bool, result=int)
    def sortGroup(self, by, desc):
        # Sort the CURRENT group by one key, once. The original reached this through
        # the grid's blank-area context menu; this front-end reaches it from the
        # group tab's menu, which is reachable even when the grid is full of cards.
        # 按一个依据"一次性"排序当前分组。原项目经网格空白处右键菜单到达；本前端从分组
        # 标签菜单到达，那个入口在网格铺满卡片时也可以点到。
        group_id = self._groups.currentId
        if group_id < 0:
            return 0
        key = str(by or "")
        if key not in ("name", "time", "freq"):
            return 0
        moved = self._adapter.backend.store.sort_group_emojis(
            group_id, by=key, desc=bool(desc))
        if moved:
            self._adapter.notify_library_changed()
            self._emit_status(self.tr("rearrange"), STATUS_BRIEF_MS)
        return int(moved)

    @Slot(int, result=int)
    def rearrangeGroup(self, columns):
        # One-click tidy: redistribute the current group row-first over `columns`
        # columns. The page supplies the count because it owns the cell width and
        # margins; computing a second formula here would let the two drift apart.
        # 一键整理：把当前分组按行优先重新分配到 `columns` 列。列数由页面提供，因为页面
        # 拥有单元格宽度与边距；在此再算一套公式会让两者漂移。
        group_id = self._groups.currentId
        if group_id < 0:
            return 0
        count = max(1, int(columns or 1))
        moved = self._adapter.backend.store.rearrange_columns(group_id, count)
        if moved:
            self._adapter.notify_library_changed()
            self._emit_status(self.tr("rearrange"), STATUS_BRIEF_MS)
        return int(moved)

    def _on_language_changed(self, code):
        self._apply_language_change(code)

    def _apply_language_change(self, code):
        # One language change retranslates EVERYTHING bound through the epoch:
        # the settings model's labels, the navigation titles, the group bar's
        # builtin names, the status line, and every `trE` binding in QML.
        # 一次语言变更重翻译所有经 epoch 绑定的内容：设置模型标签、导航标题、分组栏
        # 的内置名、状态行，以及 QML 中每个 `trE` 绑定。
        self._language_epoch += 1
        self._settings_model.retranslate()
        self._groups.reload()
        # The tray's menu is built from translated labels too, and it used to keep
        # the language it was created with until a restart: `TrayService.retranslate`
        # existed but NOTHING called it.
        # 托盘菜单同样由已翻译的标签构建，而它过去会一直保留创建时的语言直到重启：
        # `TrayService.retranslate` 存在，却"没有任何地方"调用它。
        tray = getattr(self, "_tray", None)
        if tray is not None:
            try:
                tray.retranslate(code)
            except Exception:
                log.exception("bridge: tray retranslate failed")
        self._emit_status(self._compose_status(), 0)
        self.viewChanged.emit()
        self.languageChanged.emit(code)

    @Property(int, notify=languageChanged)
    def languageEpoch(self):
        # A counter QML `trE` bindings pass back as their second argument: reading
        # it inside a binding makes the binding depend on `languageChanged`, which
        # is what retranslates every static label the moment the language flips.
        # QML 的 `trE` 绑定把它作为第二实参回传：在绑定内读取它使该绑定依赖
        # `languageChanged`——这正是语言翻转时每个静态标签立即重翻译的机制。
        return self._language_epoch

    @Slot(str, int, result=str)
    def trE(self, key, epoch):
        # `tr` with a language-epoch argument. The epoch is ignored; its READ is
        # the retranslation dependency.
        # 带语言纪元参数的 `tr`。纪元被忽略；对它的"读取"才是重翻译依赖。
        return self._adapter.tr(key)

    @Slot(str, str, int, result=str)
    def trArgsE(self, key, arguments, epoch):
        # `trArgs` with a language-epoch argument, same mechanism.
        # 带语言纪元参数的 `trArgs`，同一机制。
        import json

        try:
            kwargs = json.loads(arguments) if arguments else {}
        except (TypeError, ValueError):
            kwargs = {}
        if not isinstance(kwargs, dict):
            kwargs = {}
        try:
            return self._adapter.tr(key, **kwargs)
        except Exception:
            return self._adapter.tr(key)

    # ---- navigation / 导航 -----------------------------------------------

    # The views, in navigation order. Titles are translation keys, resolved in
    # `viewTitles` so a language change re-evaluates them.
    # 视图，按导航顺序。标题是翻译键，在 `viewTitles` 中解析，使语言变更能重新求值。
    VIEW_IDS = ("library", "settings", "about")

    @Property(int, notify=libraryChanged)
    def viewIndex(self):
        return self._view_index

    @Slot(int)
    def setViewIndex(self, index):
        index = max(0, min(int(index), len(self.VIEW_IDS) - 1))
        if index == self._view_index:
            return
        self._view_index = index
        # The settings page re-reads the stored values on entry, so an edit made
        # elsewhere is visible without a manual reload.
        # 设置页在进入时重读已存储的取值，因此在别处做的编辑无需手动重载即可见。
        if self.VIEW_IDS[index] == "settings":
            self._settings_model.load()
        self.viewChanged.emit()

    @Property("QStringList", notify=viewChanged)
    def viewIds(self):
        return list(self.VIEW_IDS)

    @Property("QStringList", notify=viewChanged)
    def viewTitles(self):
        return [self.tr(key) for key in ("all_group", "settings", "about")]

    @Property(str, notify=viewChanged)
    def currentView(self):
        return self.VIEW_IDS[self._view_index]

    # ---- models QML binds to / QML 绑定的模型 ----------------------------
    #
    # These were plain instance attributes assigned in `__init__`, which Python code can
    # read but QML CANNOT use as a model: the engine receives an opaque PyObject rather
    # than a `QAbstractItemModel`, so a `GridView { model: page.app.stickers }` bound to
    # nothing. The visible symptom was an EMPTY library — `model` was `None`, `count` was
    # 0, no delegate was ever created, and Qt reported not one warning, because from the
    # engine's point of view a null model is simply a model with no rows.
    #
    # `Property` with `constant=True` is right here: the model OBJECT never changes, only
    # its contents, and those announce themselves through the model's own signals. That is
    # the opposite of `viewIndex` above, which must NOT be writable from QML.
    #
    # 这些原本是在 `__init__` 中赋值的普通实例属性，Python 代码能读，但 QML "无法"把它当模型
    # 使用：引擎收到的是一个不透明的 PyObject 而不是 `QAbstractItemModel`，因此
    # `GridView { model: page.app.stickers }` 绑定到了空。可见症状是"素材库为空"——`model`
    # 为 `None`、`count` 为 0、从未创建任何委托，而 Qt 一条警告都没有，因为在引擎看来空模型就是
    # 没有行的模型。
    #
    # 这里用带 `constant=True` 的 `Property` 是正确的：模型"对象"永不变，变的只是内容，而内容
    # 通过模型自身的信号宣告自己。这与上面的 `viewIndex` 正好相反，后者绝不允许从 QML 写入。

    @Property(QObject, constant=True)
    def stickers(self):
        return self._stickers

    @Property(QObject, constant=True)
    def groups(self):
        return self._groups

    @Property(QObject, constant=True)
    def settings(self):
        return self._settings_model

    @Property(QObject, constant=True)
    def importer(self):
        return self._importer

    @Property(QObject, constant=True)
    def converter(self):
        return self._converter

    @Property(QObject, constant=True)
    def tray(self):
        return self._tray

    @Property(QObject, constant=True)
    def animator(self):
        # GIF 播放器必须以 Qt 属性暴露：普通属性对 QML 是不透明的 PyObject（与当年
        # `stickers` 的陷阱相同）。
        # The animator must be a Qt property: a plain attribute is an opaque
        # PyObject to QML (the same trap `stickers` once had).
        return self._animator

    # ---- stickers / 贴纸 -------------------------------------------------

    @Property(str, notify=keywordChanged)
    def keyword(self):
        return self._keyword

    @Slot(str)
    def setKeyword(self, text):
        text = (text or "").strip()
        if text == self._keyword:
            return
        self._keyword = text
        # A dedicated notification: `libraryChanged` is structural (rows added or
        # removed), while the highlight must redraw on every keystroke.
        # 专用通知：`libraryChanged` 是结构性的（行增删），而高亮必须在每次按键后重绘。
        self.keywordChanged.emit()
        self._reload_stickers()

    @Slot(str, str, result=str)
    def highlightText(self, text, keyword):
        # Render `text` with every case-insensitive occurrence of `keyword` wrapped
        # in a highlight span, for `Text.StyledText`.
        #
        # The text is HTML-ESCAPED first and the needle is escaped the same way, so
        # sticker content can never become markup. The regex is built from the escaped
        # needle, so a keyword containing `&` or `<` still matches the escaped text.
        # 把 `text` 中的每一处 `keyword`（不区分大小写）包进高亮 span，供
        # `Text.StyledText` 使用。
        #
        # 文本先做 HTML 转义，关键词按同样方式转义，因此贴纸内容永远无法变成标记。正则由
        # 转义后的关键词构建，所以含 `&` 或 `<` 的关键词仍能匹配转义后的文本。
        import html
        import re

        source = str(text or "")
        needle = str(keyword or "").strip()
        if not needle:
            return html.escape(source)
        escaped = html.escape(source)
        escaped_needle = html.escape(needle)
        try:
            pattern = re.compile(re.escape(escaped_needle), re.IGNORECASE)
        except re.error:
            return escaped
        return pattern.sub(
            lambda match: ('<font color="#E6A700"><b>'
                           + match.group(0) + "</b></font>"),
            escaped)

    def _reload_stickers(self):
        group_id = self._groups.currentId
        # A text group owns a column layout, and entering one assigns columns to
        # the cards the packer has not placed yet — the same thing the original
        # grid did in `assign_unassigned_columns` before its reload.
        # 文字分组拥有列布局，进入时给摊列器尚未放置的卡片分列——与原网格在重载前的
        # `assign_unassigned_columns` 相同。
        self._pack_text_columns()
        self._stickers.load(group_id, self._keyword)
        self._emit_status(self._compose_status())

    def _compose_status(self):
        # Built here rather than in QML because it needs translated strings with
        # placeholders, and QML string formatting of translated text is exactly
        # where a translator's placeholders get lost.
        #
        # `count` is the number of rows ACTUALLY in the grid, which `stats` cannot
        # answer: the All view folds duplicate content hashes and a keyword filters
        # by name/text, while `stats` counts raw rows and ignored the keyword
        # completely - a 3-row text group with one matching card reported "3
        # stickers" in the search status. The sticker model is loaded before this
        # runs, so its row count IS the displayed count; `stats` still supplies the
        # library-wide total.
        # 在此构建而非在 QML 里，因为它需要带占位符的已翻译字符串，而 QML 对已翻译文本的
        # 字符串格式化恰恰是译者占位符容易丢失的地方。
        #
        # `count` 是网格中"实际"的行数，而 `stats` 回答不了它："全部"视图会折叠重复内容哈希，
        # 关键字会按名称/文字过滤，而 `stats` 统计的是原始行数且完全忽略关键字——一个 3 行的
        # 文字分组在搜索到 1 张匹配卡片时，状态栏报的是"3 个表情包"。贴纸模型在本方法运行前
        # 已经加载，因此它的行数"就是"显示中的数量；`stats` 仍提供全库总数。
        group_id = self._groups.currentId
        if group_id < 0:
            scope = self.tr("all_group")
        else:
            scope = self.groupDisplayName(group_id) or self.tr("all_group")
        shown = self._stickers.count
        if self._keyword:
            # No count query at all for a search: the model already holds exactly
            # the matching rows.
            # 搜索时完全不需要计数查询：模型已恰好持有匹配的行。
            return self._t("search_result", group=scope, keyword=self._keyword,
                           count=shown)
        stats = self._adapter.backend.stats(
            None if group_id < 0 else group_id, self._keyword)
        if group_id < 0:
            # The All view shows one card per picture, so its count can be smaller
            # than the number of stored rows. Saying so is what keeps "N stickers"
            # from looking like a bug when the user knows the library holds more:
            # the original disclosed the folded duplicates and the rewrite dropped
            # that sentence.
            # "全部"视图每张图只显示一张卡，因此它的计数可能小于存储行数。说明这一点，
            # 才能让"N 个表情包"在用户知道库里有更多时不像一个缺陷：原项目披露了被折叠的
            # 重复项，而重写版丢掉了那句话。
            stored = int(stats.get("total") or 0)
            folded = stored - shown
            if folded > 0:
                return self._t("emoji_count_folded", group=scope, count=shown,
                               total=stored, folded=folded)
        return self._t("emoji_count", group=scope, count=shown,
                       total=stats["all_total"])

    @Slot(int, result=str)
    def groupDisplayName(self, group_id):
        # A group's name as the INTERFACE should show it: the built-in groups
        # (All, Default) follow the language, a user's own group keeps the name
        # the user typed. The store keeps stable names; only the display is
        # translated, so remembering/restoring a group still works across a
        # language change.
        # 界面应显示的分组名：内置分组（全部/默认）跟随语言，用户自建分组保持用户输入的
        # 名字。存储层保留稳定的名字，只翻译显示——因此跨语言变更记忆/恢复分组仍然有效。
        name = self._groups.nameOf(group_id) or ""
        group = self._adapter.store.get_group(group_id)
        if group is None or not group.get("is_builtin"):
            return name
        all_id = self._adapter.backend.store._all_group_id()
        is_all = group_id == all_id
        role = (store_schema.ROLE_ALL if is_all else store_schema.ROLE_DEFAULT)
        if not store_schema.builtin_name_is_default(group.get("name"), role):
            # The user renamed this builtin: show their name, not the translation.
            # 用户改过这个内置组的名字：显示其名字，而不是翻译。
            return name
        key = "all_group" if is_all else "default_group"
        translated = self._adapter.tr(key)
        return translated or name

    @Slot(int)
    def selectGroup(self, group_id):
        self._groups.select(group_id)
        self._reload_stickers()
        # "All" is a view, not a group, so selecting it must not overwrite the
        # remembered group: the original only wrote the name while a real group was
        # selected, which is what made "reopen on the last group I used" work after a
        # detour through All.
        # "全部"是视图而非分组，因此选中它不得覆盖记住的分组：原项目只在选中真实分组时
        # 写名字，这正是"绕道全部之后仍能回到上次用的分组"成立的原因。
        if self._adapter.settings.remember_group and group_id >= 0:
            name = self._groups.nameOf(group_id)
            # Only write when the remembered group actually changed. A settings
            # write is a full read-merge-fsync-replace of the JSON file (measured
            # 7.4 ms on the GUI thread), and re-clicking the already-selected group
            # used to pay it for a value that was already there.
            # 仅在记住的分组"确实变了"时写入。一次设置写入是对 JSON 文件的完整
            # "读取-合并-fsync-替换"（GUI 线程实测 7.4 毫秒），而重复点击已选中的分组过去
            # 会为一个本来就存在的值付这项代价。
            if name != (self._adapter.settings.last_group_name or ""):
                self._adapter.save_session(last_group_name=name)

    def _restore_group(self):
        if not self._adapter.settings.remember_group:
            self._groups.select(-1)
        else:
            self._groups.selectByName(self._adapter.settings.last_group_name
                                     or "")
        self._reload_stickers()

    # ---- an older library met an existing one / 旧素材库遇到已存在的库 ------
    #
    # The backend decides whether there is anything to ask about (it knows the candidate
    # folders and which
    # ones the user has already refused); the front-end only renders the question. See
    # `Backend.pending_legacy_merge` for why the question is asked only when this library
    # already has
    # stickers.
    # 后端决定是否有可问之事（它知道候选目录以及用户已拒绝过哪些）；前端只负责呈现这个问题。为何仅在本库
    # 已有贴纸时才发问，见 `Backend.pending_legacy_merge`。

    @Slot(result="QVariantMap")
    def legacyMergeCandidate(self):
        try:
            return self._adapter.backend.pending_legacy_merge()
        except Exception:
            log.exception("bridge: checking for a legacy library failed")
            return {}

    @Slot(str, result="QVariantMap")
    def mergeLegacyLibrary(self, directory):
        # Merge and let the library notification refresh the models: `notify("library")` inside
        # the backend
        # travels through `library_changed`, which reloads the group bar and the grid exactly once.
        #
        # The merge runs synchronously on this thread (SQLite's one connection cannot be
        # shared with a worker), but it is now batched, and the progress callback pumps
        # the event loop a few times a second so the dialog keeps painting.
        # 合并，并让素材库通知刷新模型：后端内的 `notify("library")` 经 `library_changed` 传递，恰好
        # 重载一次分组栏与网格。
        #
        # 合并在本线程同步执行（SQLite 的单连接无法与工作线程共享），但它现在已批量化，而进度回调
        # 每秒泵几次事件循环，使对话框持续绘制。
        summary = {"groups": 0, "stickers": 0, "texts": 0, "duplicates": 0,
                   "missing": 0, "failed": 0, "path": directory}
        from PySide6.QtWidgets import QApplication

        application = QApplication.instance()
        ticks = {"rows": 0}

        def progress(_done, _total):
            ticks["rows"] += 1
            if application is not None and ticks["rows"] % 50 == 0:
                application.processEvents()

        try:
            summary = self._adapter.backend.merge_legacy_library(
                directory, progress=progress)
        except Exception:
            log.exception("bridge: merging the legacy library failed")
            self._emit_status(self.tr("legacy_merge_failed"), STATUS_LONG_MS)
            return summary
        # `trArgs` takes a JSON STRING, not a dict - it `json.loads` its argument. A dict here
        # silently
        # degraded to "no placeholders", which rendered the literal `{stickers}` in the status bar.
        # `trArgs` 接收的是 JSON "字符串"而不是字典——它会对参数做 `json.loads`。传字典会静默退化为"没有
        # 占位符"，于是状态栏显示出字面的 `{stickers}`。
        self._emit_status(self.trArgs("legacy_merge_done", json.dumps({
            "stickers": summary.get("stickers", 0) + summary.get("texts", 0)})), STATUS_LONG_MS)
        return summary

    @Slot(str, result=bool)
    def dismissLegacyMerge(self, directory):
        # Record a permanent "no" for this folder; the next start will not ask again.
        # 对该目录记录永久的"不"；下次启动不再询问。
        try:
            self._adapter.backend.dismiss_legacy_merge(directory)
            return True
        except Exception:
            log.exception("bridge: recording the refused legacy library failed")
            return False

    # ---- group management / 分组管理 --------------------------------------
    #
    # The store has had `create_group`/`rename_group`/`delete_group` all along; what
    # was missing was an interface. Each operation returns a RESULT DICTIONARY rather
    # than a bare boolean, because the three failure modes a user can cause — an empty
    # name, a duplicate name, and a name the filesystem rejects — need three different
    # messages, and a boolean would collapse them into "it did not work".
    # 存储层一直有 `create_group`/`rename_group`/`delete_group`；缺的是界面。每个操作返回
    # "结果字典"而非裸布尔，因为用户能造成的三种失败——空名称、重复名称、文件系统拒绝的名称
    # ——需要三条不同消息，而布尔会把它们压成"没成功"。

    @Slot(str, str, result="QVariantMap")
    def createGroup(self, name, group_type):
        name = (name or "").strip()
        kind = str(group_type or "").strip().lower()
        if kind not in ("image", "text"):
            kind = "image"
        if not name:
            return self._group_result(False, "group_name_empty")
        existing = self._adapter.backend.store.get_group_by_name(name)
        if existing is not None:
            return self._group_result(False, "group_name_taken", existing)
        created = self._adapter.backend.store.create_group(name, kind)
        if created is None:
            # The store refuses a name whose FOLDER is already taken by another group,
            # which is a different problem from a duplicate row and is the case that
            # would otherwise leave two groups sharing one directory.
            # 存储层会拒绝"目录已被另一个分组占用"的名称，这与行重复是不同的问 题，也正是否则
            # 会让两个分组共用一个目录的情形。
            return self._group_result(False, "group_name_unusable")
        # The reload itself arrives through `adapter.library_changed`, which this
        # bridge connects to `_on_library_changed`. Calling `_on_library_changed`
        # here as well reloaded the group list AND reset the sticker model TWICE
        # per mutation (measured: 2 x `groups.reload`, 2 x `_stickers.load`, 2 x
        # `stats`, and 2 QML delegate rebuilds), because `notify_library_changed`
        # synchronously re-enters this object through the adapter.
        # 重新加载本身经 `adapter.library_changed` 到达，本桥已把它连到
        # `_on_library_changed`。在此再调一次会让每次变更重载分组列表并重置贴纸模型"两次"
        # （实测 2 次 `groups.reload`、2 次 `_stickers.load`、2 次 `stats`，以及两轮 QML 委托
        # 重建），因为 `notify_library_changed` 会经适配器同步回到本对象。
        self._adapter.notify_library_changed()
        return self._group_result(True, "group_created", {"name": name, "id": created})

    @Slot(int, str, result="QVariantMap")
    def renameGroup(self, group_id, new_name):
        new_name = (new_name or "").strip()
        group = self._adapter.backend.store.get_group(group_id)
        if group is None:
            return self._group_result(False, "group_missing")
        if not new_name or new_name == group["name"]:
            return self._group_result(False, "group_name_unchanged", group)
        # Builtin groups ARE renameable. Their identity is the `builtin_role` column,
        # not the name, so a rename cannot break lookups - and the previous release
        # allowed it. Refusing it here also made the stored name of a renamed legacy
        # group unreachable, because the display layer translated every builtin.
        # 内置分组"可以"重命名。它们的身份是 `builtin_role` 列而不是名称，因此改名不会破坏
        # 查找——上一版也允许这么做。在此拒绝还会让旧库中被改过名的内置组连名字都不可见，
        # 因为显示层翻译了每一个内置组。
        if not self._adapter.backend.store.rename_group(group_id, new_name):
            error = self._adapter.backend.store.last_group_error
            return self._group_result(False, _group_error_key(error), group)
        # See `createGroup` for why the reload is NOT called here explicitly.
        # 为什么此处不显式重载，见 `createGroup`。
        self._adapter.notify_library_changed()
        return self._group_result(True, "group_renamed",
                                 {"name": new_name, "id": group_id})

    @Slot(int, result="QVariantMap")
    def deleteGroup(self, group_id):
        group = self._adapter.backend.store.get_group(group_id)
        if group is None:
            return self._group_result(False, "group_missing")
        if group["is_builtin"]:
            return self._group_result(False, "group_builtin_locked", group)
        # How many stickers go with it, so the confirmation can say so. A user
        # deleting a group with 200 stickers deserves to know before, not after.
        # 会一并删除多少贴纸，使确认对话框能说明。删除含 200 张贴纸的分组的用户有权在"之前"
        # 知道，而不是之后。
        count = self._adapter.backend.store.count_emojis_in_group(group_id)
        was_current = self._groups.currentId == group_id
        # Where to land after deleting the selected group: the tab BEFORE it, like the
        # original. Falling back to "All" every time moved the user to a different
        # place than they were working in.
        # 删除当前分组后落到哪里：它"前面"那个标签，与原版一致。每次都回退到"全部"，会把
        # 用户带离他正在工作的地方。
        previous_id = -1
        try:
            ordered = [g["id"] for g
                       in self._adapter.backend.store.get_all_groups()]
            position = ordered.index(group_id)
            if position > 0:
                previous_id = ordered[position - 1]
        except (ValueError, TypeError):
            previous_id = -1
        if not self._adapter.backend.store.delete_group(group_id):
            return self._group_result(False, "group_delete_failed", group)
        if was_current:
            # Select the neighbour BEFORE announcing the change, so the ONE reload
            # that the notification performs already has the new selection. The
            # previous version notified first (a reload that still pointed at the
            # deleted group, i.e. an empty grid), then selected and reloaded AGAIN:
            # measured two full model resets, two delegate rebuilds and a visible
            # empty-state flash per deletion.
            # 在宣告变更"之前"选中相邻分组，使通知触发的那"一次"重载已经带有新选择。旧版本先通知
            # （一次仍指向已删除分组、即空网格的重载），然后选中并"再次"重载：实测每次删除有两次
            # 整模重置、两轮委托重建，以及一次可见的空状态闪烁。
            self._groups.select(previous_id)
            if self._adapter.settings.remember_group and previous_id >= 0:
                name = self._groups.nameOf(previous_id) or ""
                if name and name != (self._adapter.settings.last_group_name or ""):
                    self._adapter.save_session(last_group_name=name)
        # See `createGroup` for why the reload is NOT called explicitly: the
        # notification performs it exactly once.
        # 为什么此处不显式重载，见 `createGroup`：通知恰好执行一次重载。
        self._adapter.notify_library_changed()
        return self._group_result(True, "group_deleted",
                                 {"name": group["name"], "count": count})

    @Slot(int, int, result=bool)
    def reorderGroup(self, group_id, new_index):
        # Move one group tab to a new position. The store owns the `sort_order`
        # rewrite and refuses the pinned "All" row, so the QML drag only has to say
        # where the tab was dropped.
        # 把一个分组标签移到新位置。存储层负责重写 `sort_order` 并拒绝固定的"全部"行，因此
        # QML 的拖动只需说明标签落在了哪里。
        moved = self._adapter.backend.store.reorder_group(
            int(group_id), int(new_index))
        if moved:
            self._adapter.notify_library_changed()
        return bool(moved)

    @Slot(int, result="QVariantMap")
    def groupInfo(self, group_id):
        # What a rename/delete dialog needs: the name, whether it is protected, and how
        # much would be lost. One call rather than three round trips and three chances
        # to read inconsistent state.
        # 重命名/删除对话框所需的信息：名称、是否受保护、会损失多少。一次调用而不是三次往返和
        # 三次读到不一致状态的机会。
        group = self._adapter.backend.store.get_group(group_id)
        if group is None:
            return {"exists": False}
        return {
            "exists": True,
            "id": group["id"],
            "name": group["name"],
            "type": group["type"],
            "builtin": bool(group["is_builtin"]),
            "count": self._adapter.backend.store.count_emojis_in_group(group["id"]),
        }

    # Same defect as `currentImportGroupId`: the decorator declared a parameter the method does
    # not take.
    # 与 `currentImportGroupId` 同一类缺陷：装饰器声明了方法并不接受的参数。
    @Slot(result="QVariantList")
    def textGroups(self):
        # Text groups, for the "where does this text sticker go" chooser.
        # 文字分组，供"这张文字贴纸放哪"的选择器使用。
        return [{"id": group["id"], "name": group["name"]}
                for group in self._adapter.groups()
                if group["type"] == "text"]

    def _group_result(self, ok, message_key, extra=None):
        result = {"ok": bool(ok), "messageKey": message_key,
                  "message": self.tr(message_key)}
        if isinstance(extra, dict):
            result.update(extra)
        elif extra is not None:
            result.update({"id": extra.get("id"), "name": extra.get("name")})
        return result

    # ---- text stickers / 文字贴纸 ----------------------------------------

    @Slot(int, str, result="QVariantMap")
    def createTextSticker(self, group_id, text):
        # Create a text sticker in a text group.
        #
        # Refused for an image group rather than silently redirected, for the same reason
        # the importer refuses one: the store would create the row and the card would
        # have no file to show, which reads as a broken sticker rather than as a rejected
        # action.
        # 在文字分组中创建文字贴纸。
        #
        # 对图片分组明确拒绝而不是静默改道，原因与导入器拒绝时相同：存储层会建出行，而卡片没有
        # 文件可显示，读起来像一个坏掉的贴纸而不是一次被拒绝的操作。
        text = (text or "").strip()
        if not text:
            return {"ok": False, "messageKey": "text_empty",
                    "message": self.tr("text_empty")}
        if len(text) > MAX_TEXT_STICKER_CHARS:
            return {"ok": False, "messageKey": "text_too_long",
                    "message": self._t("text_too_long",
                                       limit=MAX_TEXT_STICKER_CHARS)}
        group = self._adapter.backend.store.get_group(group_id)
        if group is None:
            return {"ok": False, "messageKey": "group_missing",
                    "message": self.tr("group_missing")}
        if group["type"] != "text":
            return {"ok": False, "messageKey": "text_needs_text_group",
                    "message": self.tr("text_needs_text_group")}

        # The store de-duplicates text within a group, so a repeat is reported as such
        # instead of appearing to succeed and adding nothing.
        # 存储层会在分组内对文字去重，因此重复会被如实报告，而不是看起来成功却什么都没加。
        before = self._adapter.backend.store.count_emojis_in_group(group_id)
        created = self._adapter.backend.store.add_text_emoji(group_id, text)
        after = self._adapter.backend.store.count_emojis_in_group(group_id)
        if created is None:
            return {"ok": False, "messageKey": "text_create_failed",
                    "message": self.tr("text_create_failed")}
        if after == before:
            return {"ok": False, "messageKey": "text_duplicate",
                    "message": self.tr("text_duplicate")}
        # See `createGroup` for why the reload is NOT called here explicitly.
        # 为什么此处不显式重载，见 `createGroup`。
        self._adapter.notify_library_changed()
        return {"ok": True, "messageKey": "text_created",
                "message": self.tr("text_created"),
                "id": created, "groupId": group_id, "groupName": group["name"]}

    @Slot(result="QVariantMap")
    def textStickerTarget(self):
        # Where a new text sticker would go, so the dialog can preselect and the button
        # can be enabled only when there is somewhere to put it.
        # 新建文字贴纸会去哪里，使对话框能预选，并只在有地方可放时才启用按钮。
        group_id = self._groups.currentId
        if group_id >= 0:
            group = self._adapter.backend.store.get_group(group_id)
            if group is not None and group["type"] == "text":
                return {"ok": True, "id": group["id"], "name": group["name"]}
        for group in self._adapter.groups():
            if group["type"] == "text":
                return {"ok": True, "id": group["id"], "name": group["name"]}
        return {"ok": False}

    @Slot(int, str, result="QVariantMap")
    def setStickerTextResult(self, sticker_id, text):
        # The editing half of `createTextSticker`, as a result map.
        #
        # `setStickerText` already exists and returns a boolean for the card menu; this
        # is the same operation reported the way a DIALOG needs it, because a dialog has
        # to say WHY it refused and a boolean cannot.
        # `createTextSticker` 的编辑一半，以结果映射返回。
        #
        # `setStickerText` 已存在并为卡片菜单返回布尔值；这是同一操作以"对话框需要的方式"报告，
        # 因为对话框必须说明"为什么"拒绝，而布尔做不到。
        text = (text or "").strip()
        if not text:
            return {"ok": False, "messageKey": "text_empty",
                    "message": self.tr("text_empty")}
        if len(text) > MAX_TEXT_STICKER_CHARS:
            return {"ok": False, "messageKey": "text_too_long",
                    "message": self._t("text_too_long",
                                       limit=MAX_TEXT_STICKER_CHARS)}
        row = self._stickers.rowById(sticker_id)
        if not row:
            return {"ok": False, "messageKey": "sticker_missing",
                    "message": self.tr("sticker_missing")}
        if text == row.get("text_content"):
            return {"ok": False, "messageKey": "text_unchanged",
                    "message": self.tr("text_unchanged")}
        if not self.setStickerText(sticker_id, text):
            return {"ok": False, "messageKey": "text_create_failed",
                    "message": self.tr("text_create_failed")}
        return {"ok": True, "messageKey": "text_updated",
                "message": self.tr("text_updated")}

    @Property(int, constant=True)
    def textStickerLimit(self):
        # The limit, read by the dialog's counter so the counter and the refusal cannot
        # disagree.
        # 上限，由对话框的计数器读取，使计数器与拒绝不会产生分歧。
        return MAX_TEXT_STICKER_CHARS

    @Slot(int, result=str)
    def groupNameOf(self, group_id):
        group = self._adapter.backend.store.get_group(group_id)
        return "" if group is None else group["name"]

    @Slot(result=str)
    def currentGroupType(self):
        # The type of the selected group, or "" for the All view. Used by the new-group
        # dialog to preselect the type the user is most likely to want.
        # 选中分组的类型，"全部"视图时为空。供新建分组对话框预选用户最可能想要的类型。
        group_id = self._groups.currentId
        if group_id < 0:
            return ""
        group = self._adapter.backend.store.get_group(group_id)
        return "" if group is None else group["type"]

    @Slot(int, result="QVariantMap")
    def sticker(self, sticker_id):
        return self._stickers.rowById(sticker_id)

    # ---- card operations / 卡片操作 --------------------------------------

    @Slot(int, result=bool)
    def copySticker(self, sticker_id):
        # Put one sticker on the clipboard, in the mode the settings ask for.
        #
        # Returns True only when the clipboard was actually written, so a caller that
        # follows the copy with a synthetic paste (the card-click send path) can skip
        # the paste instead of pasting whatever was on the clipboard BEFORE - the
        # previous version returned None and `sendSticker` pasted unconditionally,
        # which turns a failed copy into "I clicked A and B got pasted".
        #
        # # Why there are two modes at all
        #
        # Chat clients disagree about what a paste means. A file URL is what QQ and
        # WeChat turn into a picture, and it is also the only form that keeps an
        # animation intact. Some clients ignore a URL and need real image bytes.
        # The original project therefore offered both and, in image mode, wrote the
        # raw `image/gif` bytes AND a first-frame bitmap (CF_DIB) AND the URL: an
        # `image/gif` payload alone is not a standard clipboard format, so clients
        # ignore it and fall back to sending a file attachment.
        #
        # # Why oversized GIFs get a temporary downscaled copy
        #
        # A 1920x1920 GIF pasted into a chat window becomes a file attachment instead
        # of an animated sticker on most clients. The store already knows how to write
        # a downscaled copy for this exact purpose; this was the one call site that
        # never used it, which is why the original's hard-won fix was missing here.
        # 按设置要求的模式把一张贴纸放进剪贴板。
        #
        # 仅在剪贴板"确实"被写入时返回 True，使随后还要合成一次粘贴的调用方（卡片点击发送
        # 路径）可以跳过粘贴，而不是粘贴剪贴板"之前"的内容——旧版本返回 None 且
        # `sendSticker` 无条件粘贴，于是"复制失败"变成了"我点的是 A，贴出来的是 B"。
        #
        # # 为什么存在两种模式
        #
        # 聊天软件对"粘贴"的理解并不一致。文件 URL 是 QQ 与微信会转换成图片的形式，也是唯一
        # 能保住动画的形式。有些客户端忽略 URL，需要真正的图片字节。因此原项目两种都提供，
        # 并在图片模式下同时写入 `image/gif` 原始字节、首帧位图（CF_DIB）与 URL：单独的
        # `image/gif` 载荷不是标准剪贴板格式，客户端会忽略它并退回发送文件附件。
        #
        # # 为什么超大 GIF 要写一份降采样的临时副本
        #
        # 1920x1920 的 GIF 粘贴到聊天窗口后，在多数客户端会变成文件附件而不是动画表情。
        # 存储层已经知道如何为此写一份降采样副本；这里正是唯一从未使用它的调用点，也正是
        # 原项目那个来之不易的修复在此缺失的原因。
        row = self._stickers.rowById(sticker_id)
        if not row:
            return False
        text = row.get("text_content")
        if text:
            QGuiApplication.clipboard().setText(text)
            self._adapter.backend.store.increment_use_count(sticker_id)
            self._global_sort_after_use(row)
            self._emit_status(self.tr("clipboard_copied"), STATUS_BRIEF_MS)
            return True

        store = self._adapter.backend.store
        path = store.emoji_filepath(row)
        if not path:
            self._emit_status(self.tr("clipboard_copy_failed"), STATUS_NORMAL_MS)
            return False

        # The send copy is the file path the clipboard will reference: the original
        # file unless it is an oversized GIF, in which case it is a downscaled temp
        # file that `cleanup_send_temps` removes at shutdown.
        # 发送副本就是剪贴板将引用的文件路径：通常是原文件；若它是超大 GIF，则是一份降采样
        # 临时文件，由 `cleanup_send_temps` 在退出时清理。
        send_path = path
        try:
            if store.is_oversized_gif(path):
                send_path = store.make_send_copy(path) or path
        except Exception:
            log.exception("copy: oversized send copy failed for %s", path)
            send_path = path

        mime = self._build_clipboard_mime(send_path)
        if mime is None:
            self._emit_status(self.tr("clipboard_copy_failed"), STATUS_NORMAL_MS)
            return False
        QGuiApplication.clipboard().setMimeData(mime)
        store.increment_use_count(sticker_id)
        self._global_sort_after_use(row)
        self._emit_status(self._copied_status(row), STATUS_NORMAL_MS)
        return True

    def _build_clipboard_mime(self, path):
        # Build the clipboard payload for one image file, or None when the file
        # cannot be decoded for the requested mode.
        #
        # The mode is read from the APPLIED settings, so a change in the settings
        # window takes effect on the next click without a restart - the same
        # contract every other setting follows.
        # 为一个图片文件构建剪贴板载荷；在所选模式下无法解码该文件时返回 None。
        #
        # 模式取自"已应用"的设置，因此设置窗口里的改动用下一次点击即生效、无需重启——与其它
        # 所有设置遵循同一契约。
        from PySide6.QtCore import QMimeData, QUrl
        from PySide6.QtGui import QImage

        mode = int(getattr(self._adapter.settings, "send_mode", schema.SEND_MODE_FILE))
        mime = QMimeData()
        urls = [QUrl.fromLocalFile(path)]

        if mode != schema.SEND_MODE_IMAGE:
            mime.setUrls(urls)
            return mime

        # Image-data mode. A GIF is read as raw bytes as well, because that is the
        # only payload that keeps its animation; the bitmap is the fallback every
        # client understands.
        # 图片数据模式。GIF 还会按原始字节读取，因为那是唯一能保住动画的载荷；位图则是所有
        # 客户端都理解的回退。
        from gifmanager.core.imaging import signatures

        if signatures.has_gif_signature(path):
            try:
                with open(path, "rb") as handle:
                    mime.setData("image/gif", handle.read())
            except OSError as exc:
                log.warning("copy: cannot read %s -> %s", path, exc)
                return None
            frame = QImage(path)
            if not frame.isNull():
                mime.setImageData(frame)
            else:
                log.warning("copy: QImage cannot decode %s (bitmap fallback skipped)",
                            path)
            mime.setUrls(urls)
            return mime

        image = QImage(path)
        if image.isNull():
            log.warning("copy: QImage cannot decode %s", path)
            return None
        mime.setImageData(image)
        # The URL is attached as well: a client that ignores image data still gets
        # something it can paste, which is strictly better than an empty clipboard.
        # 同时附带 URL：忽略图片数据的客户端仍能拿到可粘贴的内容，这严格优于空剪贴板。
        mime.setUrls(urls)
        return mime

    def _copied_status(self, row):
        # "Copied (path): name" - the original's status line, which named both the
        # mode and the sticker so the user could tell WHICH clipboard payload they
        # just got. A bare "copied" left image mode indistinguishable from file mode.
        # "已复制（路径）：名称"——原项目的状态行，同时说明模式与贴纸，使用户能分辨自己刚拿到
        # 的是哪种剪贴板载荷。一句光秃秃的"已复制"会让图片模式与文件模式无法区分。
        mode = int(getattr(self._adapter.settings, "send_mode", schema.SEND_MODE_FILE))
        mode_key = "copied_image" if mode == schema.SEND_MODE_IMAGE else "copied_path"
        name = str(row.get("original_name") or row.get("text_content") or "")
        return self._t("copied_msg", mode=self._t(mode_key), name=name)

    def _live_window(self, candidate=None):
        # A QML window can be destroyed while a Python slot still holds it; PySide
        # then raises RuntimeError on any attribute use. `shiboken6.isValid` is the
        # supported probe, with a defensive fallback for builds that do not ship
        # the helper. `candidate` comes from the QML call itself, so a stale
        # `_window` reference is not the only source of truth.
        # QML 窗口可能在 Python 槽仍持有它时被销毁；随后任何属性访问都会抛
        # RuntimeError。`shiboken6.isValid` 是受支持的探测，另加一个对未提供该
        # helper 的构建的防御性回退。`candidate` 来自 QML 调用自身，因此失效的
        # `_window` 引用不是唯一的事实来源。
        windows = [item for item in (candidate, self._window) if item is not None]
        # Last-resort fallback: a top-level window can still be alive when both
        # stored wrappers have gone stale. This is what keeps a drag-out working
        # after a long scroll/reload sequence that invalidated `_window`.
        # 最后回退：即使两个存储的包装对象都已失效，顶层窗口本身仍可能存活。这正是
        # 长距离滚动/重载序列让 `_window` 失效后拖出仍能工作的保证。
        try:
            from PySide6.QtGui import QGuiApplication

            for top_level in QGuiApplication.topLevelWindows():
                if top_level not in windows:
                    windows.append(top_level)
        except Exception:
            pass
        for window in windows:
            try:
                import shiboken6

                if not shiboken6.isValid(window):
                    continue
                self._window = window
                return window
            except Exception:
                pass
            try:
                window.isVisible()
                self._window = window
                return window
            except RuntimeError:
                continue
        self._window = None
        return None

    @Slot(int, result=bool)
    @Slot(int, "QVariant", result=bool)
    def startFileDrag(self, sticker_id, window=None):
        # Drag a sticker OUT of the window as a real file.
        #
        # The original attached a file URL to a `QDrag` on the card, so the sticker
        # could be dropped into a chat window or the desktop. A QML `Drag.Automatic`
        # would need `mimeData`, and Qt's conversion of a per-type map is where a
        # file URL becomes app-specific guesswork; building the `QMimeData` here with
        # `setUrls` is the one form Windows and every desktop target agree on, and it
        # is the same call the clipboard path already uses.
        #
        # It BLOCKS in a nested event loop until the drop finishes, which is exactly
        # how Qt's own QML drag works; the caller must not expect another mouse event
        # afterwards.
        # 把贴纸作为"真实文件"拖出窗口。
        #
        # 原项目在卡片上给 `QDrag` 附带文件 URL，使贴纸能被拖进聊天窗口或桌面。QML 的
        # `Drag.Automatic` 需要 `mimeData`，而 Qt 对"按类型映射"的转换正是文件 URL 变成
        # 应用特定猜测的地方；在此用 `setUrls` 构建 `QMimeData` 是 Windows 与每个桌面目标
        # 都认同的唯一形式，也是剪贴板路径已经在用的同一个调用。
        #
        # 它会阻塞在嵌套事件循环里直到放置结束，这正是 Qt 自己的 QML 拖拽的工作方式；调用方
        # 不得期待之后还有鼠标事件。
        row = self._stickers.rowById(sticker_id)
        if not row:
            log.warning("drag: sticker %s is no longer in the model", sticker_id)
            return False
        path = self._adapter.backend.store.emoji_filepath(row)
        window = self._live_window(window)
        if not path:
            log.warning("drag: sticker %s has no file path", sticker_id)
            return False
        if window is None:
            log.warning("drag: no live QML window for sticker %s", sticker_id)
            return False
        from PySide6.QtCore import QMimeData, QSize, QUrl
        from PySide6.QtGui import QDrag, QImageReader, QPixmap

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path)])
        # No text payload at all. The URL is enough for a file drop, and a text
        # payload made some platforms paint a second, textual drag card - the
        # redundant "copy file path" card the user asked to remove.
        # 完全不带文本载荷。文件放置只需要 URL；文本载荷会让部分平台额外画出一张文字
        # 拖拽卡片——正是用户要求删除的多余"复制文件路径"卡片。
        mime.setText("")
        try:
            drag = QDrag(window)
        except RuntimeError:
            # The QML window was destroyed between the drag start and this call
            # (teardown/quit). Forget the stale reference instead of raising into
            # the QML handler, which surfaced as "Internal C++ object already
            # deleted" and left the gesture dead.
            # QML 窗口在拖拽开始与此调用之间被销毁（退出/拆除）。遗忘失效引用，而不是
            # 把异常抛进 QML 处理器——那会显示为 "Internal C++ object already deleted"
            # 并让手势死掉。
            log.warning("drag: the QML window is gone; native drag skipped")
            self._window = None
            return False
        drag.setMimeData(mime)
        # The OS drag image is what the user sees once the pointer leaves the
        # window. Without a pixmap Windows shows a generic file icon, which makes
        # the transition from the in-scene ghost look like the sticker was lost.
        # Decode through `QImageReader` with a scaled request: `QPixmap(path)` would
        # decode the first GIF frame at its full size on the GUI thread.
        # 一旦指针离开窗口，用户看到的就是系统拖拽图像。没有 pixmap 时 Windows 会显示
        # 通用文件图标，使场景内幽灵到原生拖拽的过渡看起来像"贴纸丢了"。
        # 经 `QImageReader` 按缩放请求解码：`QPixmap(path)` 会在 GUI 线程上按原始尺寸解码
        # GIF 的第一帧。
        pixmap = QPixmap()
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        native = reader.size()
        if native.isValid():
            reader.setScaledSize(native.scaled(QSize(96, 96), Qt.KeepAspectRatio))
        image = reader.read()
        if not image.isNull():
            pixmap = QPixmap.fromImage(image)
        if not pixmap.isNull():
            drag.setPixmap(pixmap)
            drag.setHotSpot(pixmap.rect().center())
        try:
            drag.exec(Qt.CopyAction)
        except Exception:
            log.exception("drag: the native file drag failed")
            return False
        return True

    @Slot(int)
    def sendSticker(self, sticker_id):
        # The full send sequence on one card click: clipboard payload, usage
        # count, status line, then — when `auto_input` is on — one paste into
        # the chat window the focus tracker remembered. This is the click path
        # of the original project; `copySticker` stays the clipboard-only form
        # the tray and the context menu use.
        #
        # The paste happens ONLY when the copy actually wrote the clipboard. A
        # failed copy used to be followed by Ctrl+V anyway, which pasted whatever
        # the clipboard held from before (often the previous sticker) into the chat
        # window - an unrecoverable wrong message caused by an invisible failure.
        # 一次卡片点击的完整发送序列：剪贴板载荷、使用计数、状态行，然后——当
        # `auto_input` 开启时——向焦点跟踪器记住的聊天窗口粘贴一次。这是原项目的
        # 点击路径；`copySticker` 保留为托盘与右键菜单使用的纯复制形式。
        #
        # 只有复制"确实"写入剪贴板时才粘贴。复制失败后仍发 Ctrl+V 会把你剪贴板里"之前"的内容
        # （往往是上一张贴纸）贴进聊天窗口——一次不可撤销的误发，而触发它的失败是看不见的。
        row = self._stickers.rowById(sticker_id)
        if not row:
            return
        if not self.copySticker(sticker_id):
            # `copySticker` already reported why; do not paste stale contents.
            # `copySticker` 已经说明原因；不要粘贴陈旧内容。
            return
        if not self._adapter.settings.auto_input:
            return
        self._dispatch_paste()

    def _dispatch_paste(self):
        # Hand the paste sequence to a worker thread.
        #
        # The platform's paste is `sleep(60ms)` for the clipboard to settle plus
        # three 20 ms holds around the synthetic Ctrl+V - about 120 ms of
        # `time.sleep` ON THE GUI THREAD, on EVERY card click with `auto_input`
        # enabled, which is the default. These platform calls are plain OS calls
        # with no Qt objects involved, so they may run on a worker; everything that
        # reads window or focus state is captured here, on the GUI thread, first.
        # The pool has ONE thread so two fast clicks cannot interleave two Ctrl+V
        # sequences.
        # 把粘贴序列交给工作线程。
        #
        # 平台粘贴是"为剪贴板落地 sleep(60 毫秒)"加人工 Ctrl+V 前后各 20 毫秒的按压，
        # 即每次点击在"GUI 线程"上约 120 毫秒的 `time.sleep`；而 `auto_input` 默认开启。
        # 这些平台调用是纯操作系统调用、不涉及 Qt 对象，因此可以放在工作线程；所有读取窗口
        # 或焦点状态的步骤都先在 GUI 线程捕获。线程池只有"一个"线程，使两次快速点击不会
        # 交错两条 Ctrl+V 序列。
        from PySide6.QtCore import QRunnable

        target = self._focus_target()
        manager = 0
        if self._window is not None:
            try:
                manager = int(self._window.winId())
            except Exception:
                manager = 0
        input_backend = self._adapter.backend.input_backend()
        available = bool(getattr(input_backend, "available", False))
        bridge = self

        class _PasteJob(QRunnable):
            def run(self):
                try:
                    bridge._deliver_paste(target, manager, input_backend, available)
                except Exception:
                    log.exception("send: the paste job failed")

        pool = self._paste_pool()
        if pool is None:
            # No Qt pool (extremely early call): fall back to the inline path
            # rather than dropping the paste entirely.
            # 没有 Qt 线程池（极早的调用）：回退到内联路径，而不是完全丢弃这次粘贴。
            self._deliver_paste(target, manager, input_backend, available)
            return
        pool.start(_PasteJob())

    def _paste_pool(self):
        # Lazily created, one worker, private to the bridge.
        # 惰性创建、单工作线程、由本桥私有。
        if self._send_pool is None:
            from PySide6.QtCore import QThreadPool

            pool = QThreadPool(self)
            pool.setMaxThreadCount(1)
            self._send_pool = pool
        return self._send_pool

    def _deliver_paste(self, target, manager, input_backend, available):
        # Runs on the paste worker thread; touches no Qt object.
        # 在粘贴工作线程上运行；不触碰任何 Qt 对象。
        if target and target != manager and available:
            try:
                input_backend.bring_to_front(target)
            except Exception:
                log.exception("send: bring_to_front failed")
        result = self._adapter.backend.auto_send_after(60)
        if not result.get("ok"):
            reason = result.get("reason") or ""
            if result.get("skipped") == "password":
                self.pasteSkipped.emit("password")
            elif reason:
                log.info("send: paste not delivered: %s", reason)

    def _on_paste_skipped(self, kind):
        # GUI thread, via the queued signal. Says WHY nothing was pasted: a silent
        # no-op after a click reads like a broken send button.
        # GUI 线程，经排队信号。它说明"为何"没有粘贴：点击后的静默无操作读起来像发送按钮坏了。
        if kind == "password":
            self._emit_status(self._t("paste_skipped_password"), STATUS_LONG_MS)

    @Slot(float)
    def adjustCardScale(self, delta):
        # Alt+wheel card zoom: apply one step to the stored `card_scale` through
        # the same settings path the settings page uses, so the change is
        # persisted, announced, and picked up by the open settings window.
        # Alt+滚轮卡片缩放：对已存储的 `card_scale` 应用一步，走设置页所用的同一条
        # 设置路径，因此变更被持久化、宣告，并被打开的设置窗口读取。
        current = float(self._adapter.settings.card_scale or 1.0)
        minimum, maximum = schema.CARD_SCALE_MIN, schema.CARD_SCALE_MAX
        scaled = max(minimum, min(maximum, current + float(delta) * CARD_SCALE_STEP))
        if scaled == current:
            return
        # Commit the step IMMEDIATELY, not just buffer it.
        #
        # `setValue` only stages a draft for the settings dialog's 应用 button, so the old code
        # adjusted a value that nothing ever applied: the grid reads the APPLIED setting, saw no
        # change, and the gesture looked completely dead. `commitValue` coerces and applies this one
        # field without disturbing any other draft.
        # 立即提交这一步，而不只是暂存。
        #
        # `setValue` 只为设置对话框的"应用"按钮暂存草稿，因此旧代码调整了一个从未被应用的值：网格读的
        # 是"已应用"的设置，看不到变化，手势看起来完全失效。`commitValue` 只强制转换并应用这一个字段，
        # 不打扰任何其他草稿。
        # Immediate in memory, persisted once when the gesture settles.
        #
        # `persist=False` skips the settings-file write for this step; the
        # single-shot timer below writes it 300 ms after the last notch. A write
        # is a read-merge-fsync-replace of the JSON file (measured 7.4 ms), and a
        # fast wheel zoom otherwise paid that on the GUI thread for EVERY step.
        # 立即在内存中生效，手势稳定后持久化一次。
        #
        # `persist=False` 跳过这一步的设置文件写入；下面的单次定时器会在最后一格滚轮之后
        # 300 毫秒写入一次。一次写入是对 JSON 文件的"读取-合并-fsync-替换"（实测 7.4 毫秒），
        # 而快速滚轮缩放否则会为"每一格"在 GUI 线程上付这项代价。
        self._settings_model.commitValue("card_scale", round(scaled * 100),
                                         persist=False)
        if self._scale_persist_timer is None:
            from PySide6.QtCore import QTimer

            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(CARD_SCALE_PERSIST_MS)
            timer.timeout.connect(self._persist_card_scale)
            self._scale_persist_timer = timer
        self._scale_persist_timer.start()

    def _persist_card_scale(self):
        # Flush the current applied settings (the zoom steps applied above) once.
        # 把当前已应用的设置（上面应用的那些缩放手势步骤）写入一次。
        try:
            self._adapter.apply_settings(self._adapter.settings, persist=True)
        except Exception:
            log.exception("bridge: persisting the card scale failed")

    @Slot(int, str, result=bool)
    def renameSticker(self, sticker_id, new_name):
        new_name = (new_name or "").strip()
        row = self._stickers.rowById(sticker_id)
        if not row or not new_name or new_name == row.get("original_name"):
            return False
        store = self._adapter.backend.store
        store.rename_emoji(sticker_id, new_name)
        refreshed = store.get_emoji(sticker_id)
        # In-place when the row is on screen: a full reload would reset the model,
        # and a reset drops the selection and the scroll position.
        # 行在屏幕上时就地更新：完整重载会重置模型，而重置会丢掉选中集与滚动位置。
        if refreshed is None or not self._stickers.replaceRow(refreshed):
            self._adapter.notify_library_changed()
        return True

    @Slot(int, str, result=bool)
    def setStickerText(self, sticker_id, text):
        text = (text or "").strip()
        row = self._stickers.rowById(sticker_id)
        if not row or not text or text == row.get("text_content"):
            return False
        store = self._adapter.backend.store
        store.update_text_content(sticker_id, text)
        refreshed = store.get_emoji(sticker_id)
        if refreshed is None or not self._stickers.replaceRow(refreshed):
            self._adapter.notify_library_changed()
        return True

    @Slot(int, result=bool)
    def deleteSticker(self, sticker_id):
        # Delete ONE sticker, scoping the deletion to the view the user is in.
        #
        # In a concrete group a card is one row in that group, and deleting it must
        # leave the same picture in every other group: that is what the group is for.
        # In the All view a card stands for every row folded by content hash, so the
        # only comprehensible result is "the picture is gone".
        #
        # The previous version expanded to every copy in BOTH views, which read as a
        # fix for "delete does not delete" in the All view and silently destroyed the
        # user's library in every other one.
        # 删除一张贴纸，并把删除范围限定在用户所在的视图。
        #
        # 在具体分组里，一张卡就是该分组的一行，删除它必须保留其它分组中的同一张图——
        # 这正是分组的用途。在"全部"视图里，一张卡代表按内容哈希折叠出的所有行，因此
        # 唯一讲得通的结果是"这张图没了"。
        #
        # 上一版在"两种"视图里都展开到所有副本：这在"全部"视图里像是对"删除删不掉"的修复，
        # 在其余任何视图里都在静默摧毁用户的素材库。
        row = self._stickers.rowById(sticker_id)
        if not row:
            return False
        store = self._adapter.backend.store
        ids = [sticker_id]
        if self._groups.currentId < 0:
            ids = store.ids_sharing_content_hash([sticker_id]) or ids
        removed = store.delete_emojis(sorted(set(ids)))
        self._adapter.notify_library_changed()
        return removed > 0

    @Slot(result=bool)
    def deleteSelection(self):
        # Delete the current selection, expanding to copies only in the All view —
        # the same rule as `deleteSticker`, and for the same reason: a selection made
        # inside a group is a selection of rows in that group.
        # 删除当前选择，只在"全部"视图展开到副本——与 `deleteSticker` 同一条规则、同一个
        # 理由：在分组里做出的选择就是该分组里的行。
        ids = self._stickers.selectedIds()
        if not ids:
            return False
        store = self._adapter.backend.store
        expanded = ids
        if self._groups.currentId < 0:
            expanded = store.ids_sharing_content_hash(ids)
        removed = store.delete_emojis(sorted(set(expanded)))
        self._adapter.notify_library_changed()
        return removed > 0

    @Slot(int, result="QVariantList")
    def groupsForSticker(self, sticker_id):
        # Candidate targets for a move, filtered by type so the menu cannot offer
        # a move the store would then refuse.
        # 移动的候选目标，按类型过滤，使菜单不会提供一个存储随后会拒绝的移动。
        row = self._stickers.rowById(sticker_id)
        if not row:
            return []
        wants_text = bool(row.get("text_content"))
        all_id = self._adapter.backend.store._all_group_id()
        result = []
        for group in self._adapter.groups():
            # The All view is never a target: it is an aggregation, not a place.
            # “全部”绝不是目标：它是聚合视图而非存放地。
            if group["id"] == all_id or group["id"] == row.get("group_id"):
                continue
            if wants_text and group["type"] != "text":
                continue
            if not wants_text and group["type"] != "image":
                continue
            result.append({"id": group["id"], "name": group["name"]})
        return result

    @Slot(int, int, result=bool)
    def moveSticker(self, sticker_id, target_group_id):
        if self._adapter.backend.store._all_group_id() == target_group_id:
            self._emit_status(self.tr("move_failed"), STATUS_NORMAL_MS)
            return False
        if not self._adapter.backend.store.move_emoji(sticker_id,
                                                      target_group_id):
            self._emit_status(self.tr("move_failed"), STATUS_NORMAL_MS)
            return False
        self._adapter.notify_library_changed()
        return True

    @Slot(result="QVariantList")
    def moveTargetsForSelection(self):
        # Candidate move targets for the whole selection: image stickers may only enter image
        # groups and text stickers text groups, so a mixed selection gets an empty list rather
        # than a list that half-fails.
        #
        # The ALL view is excluded BY ID, not by comparing against the current group.
        #
        # The previous version skipped whichever group was current, which reads as equivalent
        # and is not: the All view is not a real group, so `currentId` is -1 while it is
        # selected, and the comparison therefore never matched the stored "全部" row. The
        # result was that "全部" appeared as a destination in the edit-mode move dialog - the
        # one place a user could pick it - even though `moveSticker` refuses it and nothing can
        # be stored into an aggregation.
        # 整个选择的候选移动目标：图片只能进图片分组、文字只能进文字分组，因此混合选择得到空列表，
        # 而不是一个会失败一半的列表。
        #
        # "全部"视图按 id 排除，而不是通过比较"当前分组"排除。
        #
        # 上一版跳过的是当前所在的那个分组，读起来等价、其实不等价："全部"不是真实分组，因此在它被
        # 选中时 `currentId` 是 -1，那个比较于是永远匹配不上存储里的"全部"行。结果是"全部"出现在
        # 编辑模式移动对话框的目的地列表里——那是用户唯一能选中它的地方——尽管 `moveSticker` 拒绝
        # 它，而且没有任何东西能存进一个聚合。
        ids = self._stickers.selectedIds()
        if not ids:
            return []
        all_id = self._adapter.backend.store._all_group_id()
        rows = [self._stickers.rowById(sticker_id) for sticker_id in ids]
        wants_text = all(bool(row.get("text_content")) for row in rows if row)
        current_group = self._groups.currentId
        result = []
        for group in self._adapter.groups():
            if group["id"] == all_id or group["id"] == current_group:
                continue
            if group["type"] != ("text" if wants_text else "image"):
                continue
            result.append({"id": group["id"], "name": group["name"]})
        return result

    @Slot(int, result=bool)
    def moveSelection(self, target_group_id):
        # Move every selected sticker into one group. Reports the outcome rather
        # than per-item failures: a batch move either happened or it did not.
        # 把所有选中的贴纸移入一个分组。报告整体结果而非逐项失败：批量移动要么发生
        # 了，要么没有。
        ids = self._stickers.selectedIds()
        if not ids:
            return False
        store = self._adapter.backend.store
        moved = store.move_emojis(ids, target_group_id)
        self._adapter.notify_library_changed()
        if moved:
            self._emit_status(
                self._t("edit_moved", count=moved), STATUS_BRIEF_MS)
            return True
        self._emit_status(self.tr("move_failed"), STATUS_NORMAL_MS)
        return False

    # ---- drag reordering / 拖拽排序 ---------------------------------------
    #
    # Reordering a sticker within its group. The store expresses position as
    # (column, index within column) and the TEXT-card packer owns the columns, so a drag
    # names a DESTINATION CARD and this translates that into the store's coordinates.
    #
    # # Why a destination card rather than an offset
    #
    # "Move one later" is ambiguous in a grid: later within the column, or later in the
    # visual flow? Naming the card the user dropped onto is what a user actually means,
    # and it is expressible in the store's terms. The first design took a numeric offset
    # and could not be implemented without inventing an ordering the store does not have.
    #
    # 在分组内重排贴纸。存储层把位置表达为（列, 列内序号），而列由文字卡片摊列器拥有，因此一次
    # 拖拽指定"目标卡片"，由此翻译成存储层的坐标。
    #
    # # 为什么用目标卡片而不是偏移量
    #
    # 在网格里"往后移一位"是有歧义的：列内往后，还是视觉流往后？点名用户拖放到的卡片才是用户
    # 真正的意思，而且可以用存储层的术语表达。最初的设计接收数值偏移量，而不发明一种存储层并不
    # 存在的排序就无法实现它。

    # ---- drag reorder / 拖拽重排 ------------------------------------------
    #
    # # Why these rewrite the WHOLE visual order
    #
    # The store is column-major and the model transposes it to row-major for the grid. "Move
    # this card to
    # the target's stored (column, order)" therefore does NOT put it beside the target on
    # screen: two cards
    # in one column land in different ROWS of the transposed grid, which is why reorders used
    # to arrive at
    # positions the user never pointed at. The front-end knows the real (visual) order and the
    # column count,
    # so it hands over the complete new sequence and the store writes it back round-robin -
    # which transposes
    # to exactly that sequence.
    # # 为什么这些槽重写"整个视觉顺序"
    #
    # 存储是列主序，而模型为网格转置成行主序。因此"把这张卡移到目标的存储（列, 位置）"并不能让它在屏幕上
    # 落在目标旁边：同一列的两张卡片在转置后的网格里处于不同的行——这正是重排结果总是落在用户并未指向的位置
    # 的原因。前端知道真实的（视觉）顺序与列数，因此交出完整的新序列，由存储层按轮转写回——转置回来恰好就是
    # 那个序列。

    @Slot(int, int, bool, result="QVariantMap")
    def reorderStickerVertical(self, sticker_id, target_sticker_id, after):
        # Vertical (column-direction) insertion: put the card at the target's
        # (column, position+offset), not at target+1 in the ROW-major list.
        #
        # `reorderSticker` moved one slot in the visual row order, so dropping on
        # the TOP/BOTTOM edge inserted into the NEXT COLUMN of the same row - the
        # reported "vertical insert still behaves like row insert".
        # 纵向（列方向）插入：把卡片放到目标的（列, 位置+偏移），而不是行主序列表的
        # target+1。
        #
        # `reorderSticker` 在视觉行序中挪一格，因此在卡片上/下边缘放置会插进同一行的
        # 下一列——这正是被报告的"纵向插入仍按行插入"。
        if sticker_id == target_sticker_id:
            return {"ok": False, "messageKey": "reorder_same",
                    "message": self.tr("reorder_same")}
        dragged = self._stickers.rowById(sticker_id)
        target = self._stickers.rowById(target_sticker_id)
        if not dragged or not target:
            return {"ok": False, "messageKey": "sticker_missing",
                    "message": self.tr("sticker_missing")}
        if dragged.get("group_id") != target.get("group_id"):
            return {"ok": False, "messageKey": "reorder_cross_group",
                    "message": self.tr("reorder_cross_group")}
        moved = self._adapter.backend.store.set_emoji_column_beside(
            sticker_id, target_sticker_id, after)
        if not moved:
            return {"ok": False, "messageKey": "reorder_failed",
                    "message": self.tr("reorder_failed")}
        self._adapter.notify_library_changed()
        return {"ok": True, "messageKey": "reorder_done",
                "message": self.tr("reorder_done"),
                "target": int(target_sticker_id), "after": bool(after)}

    @Slot(int, int, int, result="QVariantMap")
    def reorderSticker(self, sticker_id, target_sticker_id, columns):
        # Place the dragged card immediately BEFORE the target in the visual order.
        # 把被拖卡片放到目标在视觉顺序中的紧邻"之前"。
        return self._reorder_sticker(sticker_id, target_sticker_id, 0, columns)

    @Slot(int, int, int, result="QVariantMap")
    def reorderStickerAfter(self, sticker_id, target_sticker_id, columns):
        # The trailing-half variant: immediately AFTER the target.
        # 落在目标后半时的变体：紧邻"之后"。
        return self._reorder_sticker(sticker_id, target_sticker_id, 1, columns)

    def _visual_order(self):
        # The order the user actually sees: the model's row order.
        # 用户真正看到的顺序：模型的行顺序。
        return [row["id"] for row in
                (self._stickers.row(index) for index in range(self._stickers.count))]

    def _reorder_sticker(self, sticker_id, target_sticker_id, offset, columns):
        # Shared body: refuse the no-ops, move one id in the visual order, persist the whole order.
        # 公共主体：拒绝无意义的操作，在视觉顺序中移动一个 id，再持久化整个顺序。
        if sticker_id == target_sticker_id:
            return {"ok": False, "messageKey": "reorder_same",
                    "message": self.tr("reorder_same")}
        dragged = self._stickers.rowById(sticker_id)
        target = self._stickers.rowById(target_sticker_id)
        if not dragged or not target:
            return {"ok": False, "messageKey": "sticker_missing",
                    "message": self.tr("sticker_missing")}
        if dragged.get("group_id") != target.get("group_id"):
            # Reordering ACROSS groups is a move, which is a different operation with a
            # different effect on
            # the filesystem. Refused rather than silently treated as one, because "I dragged
            # it next to
            # that card" does not mean "move it to another group".
            # 跨分组重排是"移动"，那是一个对文件系统效果不同的操作。明确拒绝而不是静默当作移动处理，因为
            # "我把它拖到那张卡旁边"并不意味着"把它移到另一个分组"。
            return {"ok": False, "messageKey": "reorder_cross_group",
                    "message": self.tr("reorder_cross_group")}
        order = self._visual_order()
        if sticker_id not in order or target_sticker_id not in order:
            return {"ok": False, "messageKey": "sticker_missing",
                    "message": self.tr("sticker_missing")}
        order.remove(sticker_id)
        insert_at = order.index(target_sticker_id) + (1 if offset else 0)
        order.insert(insert_at, sticker_id)
        moved = self._adapter.backend.store.set_visual_order(
            int(dragged.get("group_id")), order, columns)
        if not moved:
            return {"ok": False, "messageKey": "reorder_failed",
                    "message": self.tr("reorder_failed")}
        # See `createGroup` for why the reload is NOT called here explicitly.
        # 为什么此处不显式重载，见 `createGroup`。
        self._adapter.notify_library_changed()
        return {"ok": True, "messageKey": "reorder_done",
                "message": self.tr("reorder_done"),
                "target": int(target_sticker_id), "after": bool(offset)}

    @Slot(int, int, int, result="QVariantMap")
    def swapSticker(self, sticker_id, target_sticker_id, columns):
        # Exchange two cards' (column, position) - the "drop on the middle of a card" gesture.
        #
        # Distinct from the insert path on purpose: dropping BETWEEN two cards shifts them,
        # dropping ON one
        # exchanges places. The front-end decides which by where the cursor is inside the
        # target cell (see
        # `_hitTestGrid`), so the two operations never have to be inferred from each other here.
        # 交换两张卡片的（列, 位置）——即"拖到卡片正中"的手势。
        #
        # 与插入路径刻意分开：落在"两张之间"会挪动它们，落在"某张之上"则互换位置。前端按光标在目标单元格内
        # 的位置决定是哪一种（见 `_hitTestGrid`），因此这里无需从一种操作推断另一种。
        if sticker_id == target_sticker_id:
            return {"ok": False, "messageKey": "reorder_same",
                    "message": self.tr("reorder_same")}
        dragged = self._stickers.rowById(sticker_id)
        target = self._stickers.rowById(target_sticker_id)
        if not dragged or not target:
            return {"ok": False, "messageKey": "sticker_missing",
                    "message": self.tr("sticker_missing")}
        if dragged.get("group_id") != target.get("group_id"):
            return {"ok": False, "messageKey": "reorder_cross_group",
                    "message": self.tr("reorder_cross_group")}
        order = self._visual_order()
        if sticker_id not in order or target_sticker_id not in order:
            return {"ok": False, "messageKey": "sticker_missing",
                    "message": self.tr("sticker_missing")}
        first, second = order.index(sticker_id), order.index(target_sticker_id)
        order[first], order[second] = order[second], order[first]
        if not self._adapter.backend.store.set_visual_order(
                int(dragged.get("group_id")), order, columns):
            return {"ok": False, "messageKey": "reorder_failed",
                    "message": self.tr("reorder_failed")}
        self._adapter.notify_library_changed()
        return {"ok": True, "messageKey": "reorder_done",
                "message": self.tr("reorder_done")}

    @Slot(result=bool)
    def canReorder(self):
        # Whether reordering makes sense for what is currently shown.
        #
        # The All view folds several groups together, so a "position" there does not
        # exist; a search result is a filtered list whose positions are the unfiltered
        # ones. Both are refused rather than silently reordering something the user
        # cannot see.
        # 当前显示的内容是否适合重排。
        #
        # "全部"视图把多个分组折叠在一起，因此那里不存在"位置"；搜索结果是一个筛选后的列表，
        # 其位置属于未筛选的列表。两者都拒绝，而不是静默重排用户看不到的东西。
        return self._groups.currentId >= 0 and not self._keyword

    @Slot(result=str)
    def reorderBlockedReason(self):
        if self._groups.currentId < 0:
            return self.tr("reorder_needs_group")
        if self._keyword:
            return self.tr("reorder_needs_no_search")
        return ""

    # ---- text masonry / 文字瀑布流 ----------------------------------------
    #
    # A TEXT group lays out as columns (the original project's masonry), and the
    # column structure lives in the store. The page reports its viewport width;
    # the packer assigns unplaced cards against that width; per-column proxies
    # let each column be its own virtualised ListView.
    # 文字分组按列布局（原项目的瀑布流），列结构存于存储层。页面报告其视口宽度；摊列器
    # 按该宽度为未放置的卡片分列；每列一个代理使每一列都是独立的虚拟化 ListView。

    @Slot(int)
    def setViewportWidth(self, width):
        width = max(0, int(width))
        if width == self._viewport_width:
            return
        self._viewport_width = width
        # A width change only matters to the column packer. Reloading the sticker
        # model here reset EVERY delegate on every resize for nothing: measured
        # 37.3 ms synchronous inside `setViewportWidth` on a 256-row IMAGE group,
        # where the masonry does not even exist and the packer has nothing left to
        # place. Reload only when the pack actually assigned something; a text
        # group whose cards are all placed renders from the stored columns, which
        # a narrower window does not change.
        # 宽度变化只对摊列器有意义。在这里重载贴纸模型会在每次缩放时把所有委托重置一遍，而
        # 毫无收益：在 256 行的"图片"分组上实测 `setViewportWidth` 内部同步耗时 37.3 毫秒，
        # 而那种分组甚至没有瀑布流、摊列器也没有剩下可放置的卡片。仅在摊列"确实"分配了东西时
        # 才重载；卡片全部已放置的文字分组按存储的列渲染，窗口变窄并不改变它们。
        changed = self._pack_text_columns()
        # A text masonry also has to FOLLOW the width once its cards are placed; see
        # the method's comment for the frozen-layout bug this repairs.
        # 文字瀑布流在卡片已放置后还必须"跟随"宽度；被冻住的布局缺陷见该方法注释。
        if self._reflow_text_columns():
            changed = True
        if changed:
            self._stickers.load(self._groups.currentId, self._keyword)
            self._emit_status(self._compose_status())

    def _reflow_text_columns(self):
        # Re-flow a text group's masonry when the window width changed enough that the
        # stored column count no longer fits (or leaves room for another column).
        #
        # 1.0.6 did exactly this on a 150 ms debounce: narrowing merged overflowing
        # columns, widening added as many as fitted. The rewrite only packed UNPLACED
        # cards, so once a group had been laid out its masonry was frozen: shrinking
        # the window clipped the last column and widening left a blank strip.
        # 当窗口宽度变化到"存储的列数放不下"（或还能多放一列）时，重新排布文字分组的
        # 瀑布流。
        #
        # 1.0.6 正是在 150 毫秒防抖后这样做：缩窄合并溢出列，拉宽则补足能放下的列数。
        # 重写版只摊列"未放置"的卡片，因此分组一旦排过版，它的瀑布流就被冻住了：窗口
        # 缩窄会裁掉最后一列，拉宽则留下一条空白。
        group_id = self._groups.currentId
        if group_id < 0 or self._keyword:
            return False
        if self._viewport_width <= 0:
            return False
        store = self._adapter.backend.store
        group = store.get_group(group_id)
        if group is None or group.get("type") != "text":
            return False
        usable = self._viewport_width - 2 * self._grid_margin()
        if usable <= 0:
            return False
        rows = store.get_emojis_by_group(group_id)
        if not rows:
            return False
        from gifmanager.core import grid_layout
        from gifmanager.frontend.qml import models as sticker_models

        def width_of(row):
            text = row.get("text_content") or ""
            if text:
                return sticker_models.text_natural_width(text)
            return sticker_models.TEXT_IMAGE_CARD_WIDTH

        desired = grid_layout.fit_column_count(
            rows, usable, sticker_models.TEXT_MASONRY_SPACING, width_of)
        current = int(store.text_max_col(group_id)) + 1
        if desired == current:
            return False
        moved = store.rearrange_columns(group_id, desired)
        if moved:
            log.info("masonry: %s columns -> %s for group %s (width %s)",
                     current, desired, group_id, self._viewport_width)
        return moved > 0

    def _grid_margin(self):
        from gifmanager.frontend.qml.theme import METRICS

        return METRICS["gridMargin"]

    def _pack_text_columns(self):
        # Assign unplaced cards against the reported viewport width. Called from
        # the reload path BEFORE the rows are read, so the fresh (column, order)
        # lands in the same load. The All view and searches never pack; a text
        # group packs for its masonry and an image group packs so its drags have
        # placed cards to work with.
        # 按报告的视口宽度为未放置的卡片分列。在读取行"之前"由重载路径调用，使新的
        # （列, 位置）落入同一次加载。"全部"视图与搜索从不摊列；文字分组为瀑布流而摊列，
        # 图片分组摊列是让拖拽有已放置的卡片可用。
        if self._viewport_width <= 0 or self._groups.currentId < 0:
            return False
        if self._keyword:
            return False
        # The pack's usable width must match the grid's own margins (theme
        # `gridMargin` on each side), or the packer's column count drifts from
        # the view's and a drop lands one column off.
        # 摊列的可用宽度必须与网格自身的边距（两侧的 theme `gridMargin`）一致，否则
        # 摊列器的列数会与视图漂移，放置会偏一列。
        from gifmanager.frontend.qml.theme import METRICS

        margin = METRICS["gridMargin"]
        return bool(self._stickers.packTextColumns(
            self._viewport_width - 2 * margin, self._groups.currentId))

    @Property(int, notify=stickerCountChanged)
    def textColumnCount(self):
        return self._stickers.columnCount

    @Slot(int, result=QObject)
    def textColumnModel(self, column):
        # One proxy per column, cached: the proxy object identity must stay stable
        # or a ListView would rebuild its delegates on every binding re-read.
        # 每列一个代理并缓存：代理对象标识必须稳定，否则 ListView 会在每次绑定重读时
        # 重建委托。
        proxy = self._column_proxies.get(column)
        if proxy is None:
            from gifmanager.frontend.qml.models import ColumnProxy

            proxy = ColumnProxy(self._stickers, column)
            self._column_proxies[column] = proxy
        return proxy

    @Slot(int, result=int)
    def textColumnWidth(self, column):
        return self._stickers.columnWidth(column)

    @Slot(int, result=str)
    def stickerFileUrl(self, sticker_id):
        # The `file://` URL an `Image` element can load. Exposed so the hover
        # preview can show the same source the card shows.
        # `Image` 元素可加载的 `file://` URL。暴露它是为了让悬停预览显示与卡片相同的源。
        row = self._stickers.rowById(sticker_id)
        if not row:
            return ""
        path = self._adapter.backend.store.emoji_filepath(row)
        if not path:
            return ""
        from PySide6.QtCore import QUrl

        return QUrl.fromLocalFile(path).toString()

    @Slot(int, result=str)
    def filePathOf(self, sticker_id):
        # A separate call from `stickerFileUrl` because the two are genuinely different
        # things: `Image` needs a URL and the decoder needs a path, and having the bridge
        # hand out the right one to each caller is cheaper and less error-prone than
        # converting in QML or in the card.
        # 贴纸背后的文件系统路径，供动画器使用。
        #
        # 与 `stickerFileUrl` 分开是因为两者确实是不同的东西：`Image` 需要 URL，解码器需要
        # 路径，而由桥向每个调用方交出正确的那个，比在 QML 或卡片里转换更省也更不易错。
        row = self._stickers.rowById(sticker_id)
        if not row:
            return ""
        return self._adapter.backend.store.emoji_filepath(row) or ""

    @Slot(int, int, result="QVariantList")
    def stickerIdsInRange(self, first, last):
        # Ids of a row range in one call. The page's in-viewport list uses this
        # instead of `model.index()` + `model.data()` per cell, which cost 2-3
        # Python round trips per card and was re-evaluated on scroll and on every
        # selection change.
        # 一次调用取得一段行区间的 id。页面的在屏列表用它替代每格的
        # `model.index()` 加 `model.data()`——那是每张卡片 2-3 次 Python 往返，且会在
        # 滚动时与每次选择变化时重算。
        return self._stickers.idsInRange(first, last)

    @Slot(str, int, result=str)
    def previewUrlFor(self, path, edge):
        # A provider rather than the file's own `file://` URL, because loading a 5-8 MB animated
        # GIF through a QML `Image` decodes EVERY frame at full size on the GUI thread. The
        # provider asks `QImageReader` for frame 0 at the target size instead.
        #
        # Exposed through the bridge rather than computed in QML because the URL needs the path's
        # hash prefix, which lives in the animator's registry — a QML-side concatenation would
        # have to duplicate that hashing and would silently produce a URL the provider cannot
        # resolve.
        # `path` 的静态帧在 `edge` 像素下的提供器 URL。
        #
        # 用提供器而不是文件自身的 `file://` URL，因为经 QML 的 `Image` 加载一个 5-8MB 的动画 GIF
        # 会在 GUI 线程上按原尺寸解码"每一帧"。提供器改为向 `QImageReader` 请求目标尺寸的第 0 帧。
        #
        # 经桥暴露而不是在 QML 里计算，因为该 URL 需要路径的哈希前缀，而它住在动画器的注册表里——QML
        # 侧拼接就得重复那套哈希，并会静默产出提供器无法解析的 URL。
        from gifmanager.frontend.qml.animator import preview_url

        return preview_url(str(path or ""), int(edge))

    @Property(int, constant=True)
    def stickerIdRole(self):
        # The integer Qt role for a sticker's id, so QML can read an id out of the model.
        #
        # Needed by the drag-sweep, which asks the grid `indexAt(x, y)` for a row index and then
        # must turn that index back into an id to call `setSelected`. QML cannot name the role
        # itself: the roles are Python class attributes on the model and are not exposed as QML
        # properties, so `grid.model.IdRole` resolves to `undefined` and every selection call
        # would pass `undefined` - a silent no-op.
        # 贴纸 id 对应的整数 Qt 角色，使 QML 能从模型里读出一个 id。
        #
        # 拖拽扫选需要它：它用 `indexAt(x, y)` 向网格要一个行索引，随后必须把该索引换回 id 才能调用
        # `setSelected`。QML 无法自己命名该角色：角色是模型上的 Python 类属性、并未作为 QML 属性暴露，
        # 因此 `grid.model.IdRole` 会解析为 `undefined`，每次选择调用都会传入 `undefined`——一个静默的
        # 空操作。
        from gifmanager.frontend.qml.models import StickerListModel

        return int(StickerListModel.IdRole)

    @Slot(int, result=int)
    def copiesOf(self, sticker_id):
        # How many stored copies the sticker has, so a dialog can warn before one
        # delete removes several rows.
        # 该贴纸存储了多少份副本，使对话框能在一次删除会移除多行之前给出提示。
        row = self._stickers.rowById(sticker_id)
        if not row:
            return 0
        return len(self._adapter.backend.store.get_emoji_copies(row))

    @Slot(int, result="QVariantList")
    def copiesForSticker(self, sticker_id):
        # The stored copies of one picture, one entry per group, for the All view's
        # "which copies should go?" dialog. Group names come from the store rather
        # than from the model, because the copies live in groups that are not on
        # screen — including text groups never shown in the All view.
        # 同一张图存储的每一份副本、每分组一条，供"全部"视图的"删哪些副本？"对话框使用。
        # 分组名取自存储层而不是模型，因为这些副本位于并不在屏幕上的分组里——包括"全部"
        # 视图从不显示的文字分组。
        row = self._stickers.rowById(sticker_id)
        if not row:
            return []
        store = self._adapter.backend.store
        copies = store.get_emoji_copies(row)
        all_id = store._all_group_id()
        result = []
        for copy in copies:
            group = store.get_group(copy.get("group_id")) or {}
            group_id = int(copy.get("group_id") or 0)
            if group_id == all_id:
                continue
            result.append({
                "id": int(copy["id"]),
                "groupId": group_id,
                "groupName": str(group.get("name") or ""),
                "name": str(copy.get("original_name") or ""),
            })
        return result

    @Slot("QVariantList", result=bool)
    def deleteStickerCopies(self, copy_ids):
        # Delete exactly the copies the user checked. Separate from `deleteSticker`
        # because the checked set is the user's decision, not something to re-derive
        # from a content hash after the dialog closed.
        # 精确删除用户勾选的那些副本。与 `deleteSticker` 分开，因为勾选集是用户的决定，
        # 而不是对话框关闭后还要从内容哈希重新推导的东西。
        ids = []
        for value in copy_ids or []:
            try:
                ids.append(int(value))
            except (TypeError, ValueError):
                continue
        if not ids:
            return False
        removed = self._adapter.backend.store.delete_emojis(sorted(set(ids)))
        self._adapter.notify_library_changed()
        return removed > 0

    # ---- selection / 选择 ------------------------------------------------

    @Slot()
    def selectAll(self):
        # A TOGGLE, exactly like the original's `_edit_select_all`.
        #
        # `target = selection_count() < len(data)`: if everything is already selected, clear;
        # otherwise select everything. Selecting unconditionally made the button one-way - pressing
        # it
        # twice left the user fully selected with no way back through the same control.
        #
        # The comparison is against the WHOLE current data set, not the visible cards, for the
        # reason
        # the original documents: a lazily-built grid only materialises the visible band, so
        # counting
        # cards would clear the selection while the user is looking at a partially-scrolled list and
        # believe they had selected everything.
        # 与原版 `_edit_select_all` 完全一致的"切换"。
        #
        # `target = selection_count() < len(data)`：若已全选则清空，否则全选。无条件全选会让按钮变成
        # 单向的——按两次之后用户处于全选状态，却无法通过同一个控件回去。
        #
        # 比较的是"整个"当前数据集而不是可见卡片，理由与原版所述相同：懒构建的网格只物化可见区间，按卡片
        # 计数会在用户看着滚动到一半的列表时清空选择，而用户以为自己已全选。
        total = self._stickers.count
        if total and self._stickers.selectedCount < total:
            self._stickers.selectAll()
        else:
            self._stickers.clearSelection()

    @Slot(result=bool)
    def allSelected(self):
        # Whether every item in the current set is selected, so the button can label itself.
        # 当前集合是否已全部选中，使按钮能自我标注。
        total = self._stickers.count
        return bool(total) and self._stickers.selectedCount >= total

    @Slot()
    def clearSelection(self):
        self._stickers.clearSelection()

    # ---- display settings the pages read directly / 页面直接读取的显示设置 ----
    #
    # Exposed as their own properties rather than making QML index into a settings
    # map: a `notify` signal on a property re-evaluates the binding, whereas a map
    # lookup does not, so `app.settings["card_scale"]` would silently not update.
    # 作为独立属性暴露，而不是让 QML 去索引设置映射：属性的 `notify` 信号会让绑定重新
    # 求值，而映射查找不会，因此 `app.settings["card_scale"]` 会静默不更新。

    @Property(float, notify=settingsChanged)
    def cardScale(self):
        return float(self._adapter.settings.card_scale)

    @Property(float, notify=settingsChanged)
    def hoverZoom(self):
        return float(self._adapter.settings.hover_zoom)

    @Property(float, notify=settingsChanged)
    def scrollSensitivity(self):
        # How far one wheel notch moves the content, as a multiple of the platform's own delta.
        #
        # Read by the library page's wheel handlers rather than applied in Python, because
        # scrolling is a
        # presentation concern: the same setting could mean something else in another front-end.
        # 一格滚轮移动内容多远，以平台自身增量的倍数表示。
        #
        # 由表情库页的滚轮处理器读取，而不是在 Python 里施加，因为滚动是呈现层关注点：同一设置在另一个
        # 前端里可能意味着别的。
        return float(self._adapter.settings.scroll_sensitivity)

    @Property(int, notify=settingsChanged)
    def nameFontSize(self):
        return int(self._adapter.settings.name_font_size)

    @Property(bool, notify=settingsChanged)
    def showNames(self):
        return bool(self._adapter.settings.show_emoji_name)

    @Property(bool, notify=settingsChanged)
    def hoverPreviewEnabled(self):
        return bool(self._adapter.settings.hover_preview_enabled)

    @Property(int, notify=settingsChanged)
    def textLimitSingle(self):
        # Text preview truncation for single-line stickers, the same limits the
        # original project applied (`text_preview_limit_single`).
        # 单行文字贴纸的预览截断上限，与原项目应用的限制相同。
        return int(getattr(self._adapter.settings,
                           "text_preview_limit_single", 100))

    @Property(int, notify=settingsChanged)
    def textLimitMulti(self):
        # The multi-line variant of the same limit.
        # 同一限制的多行版本。
        return int(getattr(self._adapter.settings,
                           "text_preview_limit_multi", 200))

    def _apply_animation_settings(self):
        # Push the render-mode settings into the animator.
        #
        # Called at construction and on every settings change, so the animator cannot hold a
        # cap the user has since changed.
        #
        # # The cap is the COUNT in both modes
        #
        # This used to set the cap to 0 whenever the mode was not `auto`, which made every GIF
        # static in `manual` mode no matter what the count said. That is what happened to a
        # configuration of `gif_render_mode='manual', gif_render_count=18`: the count was
        # present and non-zero, and the check that reads it lived only in the `auto` branch, so
        # the number was ignored and the whole library froze. "Pick the number of animated
        # stickers yourself" cannot reasonably mean "animate none of them".
        #
        # A count of 0 is the real "show stills" signal, because 0 is the value a user reaches
        # by turning the count all the way down. `GIF_RENDER_COUNT_MIN` is 1, so 0 is
        # unambiguous and does not collide with any selectable value.
        #
        # 把渲染模式设置推入动画器。
        #
        # 在构造时与每次设置变更时调用，使动画器不会持有用户已经改过的上限。
        #
        # # 两种模式下上限都是"数量"
        #
        # 这里过去在模式不是 `auto` 时把上限设为 0，使 `manual` 模式下所有 GIF 都变成静态，
        # 无论数量写的是什么。`gif_render_mode='manual', gif_render_count=18` 的配置正是如此：
        # 数量存在且非零，而读取它的判断只写在 `auto` 分支里，于是那个数字被忽略、整个素材库冻结。
        # "自己挑选动画贴纸的数量"不可能合理地意味着"一个都不动"。
        #
        # 数量为 0 才是真正的"显示静态图"信号，因为 0 是用户把数量调到最低时会得到的值。
        # `GIF_RENDER_COUNT_MIN` 是 1，因此 0 不含歧义、也不与任何可选值冲突。
        animator = getattr(self, "_animator", None)
        if animator is None:
            return
        from gifmanager.core import settings as settings_schema

        animator.setEnabled(True)
        count = int(self._adapter.settings.gif_render_count)
        mode = self._adapter.settings.gif_render_mode
        if mode == settings_schema.RENDER_AUTO:
            # `auto` with a count of 0 means "you pick", so it becomes the maximum. `auto` with
            # an explicit count honours it.
            # `auto` 且数量为 0 意味着"你来定"，因此取最大值；`auto` 且有显式数量时尊重它。
            animator.setMaxAnimated(
                count if count > 0 else settings_schema.GIF_RENDER_COUNT_MAX)
            return
        # `manual`: a count of 0 is the "show stills" signal, and any other value IS the cap.
        # Setting the cap to 0 for EVERY value was the bug: a stored
        # `gif_render_count=18` was ignored and the whole library froze.
        # `manual`：数量为 0 是"显示静态图"的信号，其他任何取值"就是"上限。对"每一个"取值都把
        # 上限设为 0 才是那个缺陷：已存的 `gif_render_count=18` 被忽略，整个素材库冻结。
        animator.setMaxAnimated(count)

    @Property(bool, notify=settingsChanged)
    def animationEnabled(self):
        # True when playback should be offered at all. A manual render mode with a cap of
        # zero means "show stills", which QML expresses by not registering frames.
        # 是否应提供播放。上限为零的手动渲染模式意味着"显示静态图"，QML 通过不注册帧来表达。
        return self.maxAnimated > 0

    @Property(int, notify=settingsChanged)
    def maxAnimated(self):
        animator = getattr(self, "_animator", None)
        if animator is None:
            return 0
        return animator.maxAnimated

    @Property(str, notify=settingsChanged)
    def themeName(self):
        return self._adapter.settings.theme

    @Property(str, notify=languageChanged)
    def language(self):
        return self._adapter.settings.language

    @Property("QStringList", notify=languageChanged)
    def languages(self):
        return list(self._adapter.available_languages())

    # ---- settings / 设置 -------------------------------------------------

    @Property(str, notify=settingsChanged)
    def settingsTheme(self):
        return self._adapter.settings.theme

    @Slot(str)
    def setLanguage(self, code):
        self._adapter.set_language(code)

    @Slot()
    def resetSettings(self):
        self._settings_model.resetToDefaults()

    @Slot()
    def reloadSettings(self):
        # Discard unsaved edits by re-reading the store, then tell the models, so
        # the page and the rest of the interface cannot disagree.
        # 通过重读存储丢弃未保存的编辑，随后通知模型，使页面与界面其余部分不会不一致。
        self._adapter.load_settings()
        self.settingsChanged.emit([])

    @Slot(int, result=str)
    def keyName(self, qt_key):
        # Portable key name for a Qt key code, so the QML hotkey field stores the
        # same string the platform layer registers and the settings file keeps.
        # Qt 键码对应的可移植按键名，使 QML 热键字段存储的字符串与平台层注册、设置文件
        # 保存的完全一致。
        from gifmanager.frontend.qt.hotkey_capture import key_from_qt

        return key_from_qt(qt_key) or ""

    # ---- hotkey capture / 热键捕获 --------------------------------------
    #
    # # Why the capture lives in Python instead of in `Keys.onPressed`
    #
    # The QML version required the `TextField` to hold ACTIVE focus. Inside a `Loader` inside a
    # `Repeater`, a field that is `readOnly` and only gets focus from an overlay `MouseArea`
    # frequently
    # does not have it at the moment a key arrives - the click focuses the overlay, the window loses
    # activation, or focus moves on the next repaint. The result was the reported symptom: pressing
    # a
    # key changed nothing, with no error anywhere.
    #
    # An application-wide event filter has no such dependency: while the field is armed, EVERY key
    # press in the process is seen, which is also what makes modifier combinations reliable - the
    # filter reads `event.modifiers()` from the same event that carries the key, so Ctrl+Shift+F9 is
    # one atom rather than three key presses racing each other.
    #
    # The extra keys are swallowed (returning True) only while armed, so arming cannot leak
    # keystrokes
    # into the rest of the interface.
    #
    # 捕获放在 Python 而不是 `Keys.onPressed` 里。
    #
    # # 为什么捕获放在 Python 而不是 `Keys.onPressed`
    #
    # QML 版本要求 `TextField` 持有"活动焦点"。在 `Repeater` 内的 `Loader` 里，一个 `readOnly` 且只能
    # 通过覆盖的 `MouseArea` 获得焦点的字段，在按键到达时经常并没有焦点——点击把焦点给了覆盖层、窗口
    # 失去激活、或焦点在下一次重绘时移走。结果就是用户报告的症状：按键毫无变化，且任何地方都没有报错。
    #
    # 应用级事件过滤器没有这个依赖：字段处于"待捕获"状态时，进程里的"每一次"按键都会被看到，这也正是
    # 修饰键组合可靠的原因——过滤器从携带按键的"同一个事件"读取 `event.modifiers()`，因此 Ctrl+Shift+F9
    # 是一个原子操作，而不是三次互相竞争的按键。
    #
    # 只有在待捕获期间才吞掉按键（返回 True），因此"待捕获"不会把击键泄漏到界面其余部分。

    @Slot(str)
    def beginHotkeyCapture(self, field):
        # Arm the capture for one settings field.
        # 为一个设置字段进入待捕获状态。
        if not field:
            return
        self._hotkey_field = field
        if self._hotkey_filter is None:
            from PySide6.QtCore import QCoreApplication

            application = QCoreApplication.instance()
            if application is None:
                return
            self._hotkey_filter = _HotkeyCaptureFilter(self)
            application.installEventFilter(self._hotkey_filter)

    @Slot()
    def endHotkeyCapture(self):
        # Disarm, and say so, so the field can drop its "armed" styling.
        # 解除待捕获并通知，使字段可以撤掉"已就绪"的样式。
        self._end_hotkey_capture()
        self.hotkeyCaptureEnded.emit()

    def _end_hotkey_capture(self):
        if self._hotkey_filter is not None:
            from PySide6.QtCore import QCoreApplication

            application = QCoreApplication.instance()
            if application is not None:
                application.removeEventFilter(self._hotkey_filter)
            self._hotkey_filter = None
        self._hotkey_field = ""

    def _capture_hotkey_event(self, event):
        # Handle one key event while armed. Returns True when the event was consumed.
        # 待捕获期间处理一个按键事件。被消费时返回 True。
        from PySide6.QtCore import Qt

        from gifmanager.frontend.qt.hotkey_capture import key_from_qt

        key = event.key()
        # A bare modifier is not a hotkey: the user is on the way to a combination, so the event is
        # swallowed (it must not reach the interface) but nothing is stored.
        # 单独的修饰键不是热键：用户正在前往一个组合键，因此事件被吞掉（不能传到界面）但不存储任何东西。
        if key in (Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt,
                   Qt.Key.Key_Meta, Qt.Key.Key_AltGr):
            return True
        field = self._hotkey_field
        if key == Qt.Key.Key_Escape:
            # ESC clears, exactly as the original dialog did.
            # ESC 清空，与原对话框完全一致。
            self._settings_model.commitValue(field, "")
            self.hotkeyCaptured.emit(field, "")
            self._end_hotkey_capture()
            self.hotkeyCaptureEnded.emit()
            return True
        name = key_from_qt(key)
        if not name:
            # An unmapped key is left alone: swallowing it would make the field feel broken while
            # storing nothing, and letting it through means Escape still works.
            # 未映射的按键不做处理：吞掉它会让字段"看起来坏了"却什么都没存，放它过去则意味着 ESC 仍然有效。
            return True
        parts = []
        modifiers = event.modifiers()
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            parts.append("Ctrl")
        if modifiers & Qt.KeyboardModifier.AltModifier:
            parts.append("Alt")
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            parts.append("Shift")
        if modifiers & Qt.KeyboardModifier.MetaModifier:
            parts.append("Meta")
        parts.append(name)
        text = "+".join(parts)
        # A SINGLE key is a valid shortcut, and it is the default one.
        #
        # The previous version refused a bare letter, digit or F-key on the theory that registering
        # one
        # would steal it from every application. That theory is wrong for this feature: the shipped
        # default is F10 with `modifiers == 0`, the original project's dialog accepted a lone key,
        # and
        # `RegisterHotKey` is happy with one - so the extra rule rejected exactly the values the
        # rest of
        # the system already produces. Combinations remain fully supported; they are simply not
        # required.
        # "单个"按键是合法快捷键，而且它就是默认值。
        #
        # 上一版以"注册裸键会从系统上每个应用手里抢走它"为由，拒绝裸字母、数字与 F 键。对这个功能而言
        # 那个理由不成立：随包默认值就是 `modifiers == 0` 的 F10，原项目的对话框接受单键，而
        # `RegisterHotKey` 也完全接受单键——因此那条额外规则恰好拒绝了系统其余部分一直在产生的值。
        # 组合键仍然被完整支持，只是不再"强制"要求。
        # COMMIT, not draft.
        #
        # `setValue` only stages an edit for the settings dialog's 应用 button, so with it the new
        # sequence sat in a buffer: the preview table kept the old one, the registered key kept the
        # old
        # one, and nothing changed until the user pressed a button they had no reason to press. The
        # capture already knows the value is final, so it applies it.
        #
        # 提交，而不是草稿。
        #
        # `setValue` 只为设置对话框的"应用"按钮暂存编辑，因此用它时新序列停在缓冲里：预览表仍显示旧的、
        # 已注册的键仍是旧的，直到用户按下一个他毫无理由去按的按钮。捕获本身已经知道该值就是最终值，
        # 因此它直接应用。
        self._settings_model.commitValue(field, text)
        self.hotkeyCaptured.emit(field, text)
        self._end_hotkey_capture()
        self.hotkeyCaptureEnded.emit()
        return True


    # ---- settings apply / 设置应用 ---------------------------------------

    @Slot()
    def applySettings(self):
        # Commit the settings dialog's pending edits, and NEVER raise.
        #
        # The QML 确定 button is `applyPending(); close()`. If `applyPending` raises - a coercion the
        # schema rejects, a platform service that is unavailable, a registry write that fails - the
        # exception propagates out of the QML statement and `close()` never runs, so the window
        # stays
        # open and NOTHING is saved. That is exactly the reported "clicking save does not close the
        # settings window": the failure was in the apply step, and the close was its silent victim.
        #
        # Returning a bool instead of raising keeps the two operations independent at the call site.
        # 提设置对话框的待定编辑，并且"绝不抛出"。
        #
        # QML 的"确定"按钮是 `applyPending(); close()`。如果 `applyPending` 抛异常——schema 拒绝的
        # 强制转换、不可用的平台服务、失败的注册表写入——异常会从 QML 语句中传播出去，`close()` 永远
        # 不会执行，于是窗口留在原地且"什么都没保存"。这正是用户报告的"点击保存后不会关闭设置窗口"：
        # 失败发生在应用步骤，而关闭是它无声的受害者。
        #
        # 返回布尔值而不是抛出，使两个操作在调用点彼此独立。
        try:
            self._settings_model.applyPending()
            return True
        except Exception:
            log.exception("settings: applying pending edits failed")
            return False


    @Slot(str, result=bool)
    def supports(self, capability):
        return self._adapter.supports(capability)

    @Property("QVariantMap", notify=settingsChanged)
    def capabilities(self):
        return dict(self._adapter.platform_report().get("capabilities", {}))

    # ---- application / 应用 ---------------------------------------------

    def _t(self, key, **kwargs):
        # Internal translation with placeholders.
        #
        # The QML-facing `tr` slot cannot accept keyword arguments — a PySide6
        # `Slot` cannot declare them — so Python-side callers that need
        # placeholders use this instead of overloading the slot's signature, which
        # would silently stop it registering.
        # 带占位符的内部翻译。
        #
        # 面向 QML 的 `tr` 槽无法接收关键字参数——PySide6 的 `Slot` 无法声明它们——因此
        # 需要占位符的 Python 侧调用方使用本方法，而不是去重载槽的签名（那会让它静默注册
        # 失败）。
        try:
            return self._adapter.tr(key, **kwargs)
        except Exception:
            log.exception("bridge: translation failed for %r", key)
            return key

    @Property(str, constant=True)
    def appName(self):
        return APP_NAME

    @Property(str, constant=True)
    def licenseText(self):
        # The MIT licence, read from the bundled LICENSE file so the About page
        # cannot drift from what the repository ships. A packaged build without
        # the file still shows the licence's substance rather than nothing.
        # MIT 许可，读自随包的 LICENSE 文件，使关于页不会与仓库发布的内容漂移。
        # 没有该文件的打包构建仍显示许可的实质内容而不是空白。
        import os

        candidates = []
        try:
            from gifmanager.core import paths

            root = paths.resources_dir()
            if root:
                # Source layout: <repo>/resources → <repo>/LICENSE.
                # 源码布局：<repo>/resources → <repo>/LICENSE。
                candidates.append(os.path.join(os.path.dirname(root),
                                               "LICENSE"))
                candidates.append(os.path.join(root, "LICENSE"))
        except Exception:
            pass
        for candidate in candidates:
            try:
                if os.path.isfile(candidate):
                    with open(candidate, "r", encoding="utf-8") as handle:
                        text = handle.read().strip()
                    if text:
                        return text
            except OSError:
                continue
        return "\n".join([
            "MIT License",
            "",
            "Copyright (c) 2026 LwoSnow",
            "",
            "Permission is hereby granted, free of charge, to any person obtaining a copy",
            'of this software and associated documentation files (the "Software"), to deal',
            "in the Software without restriction, including without limitation the rights",
            "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell",
            "copies of the Software, and to permit persons to whom the Software is",
            "furnished to do so, subject to the following conditions:",
            "",
            "The above copyright notice and this permission notice shall be included in all",
            "copies or substantial portions of the Software.",
            "",
            'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR',
            "IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,",
            "FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE",
            "AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER",
            "LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,",
            "OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE",
            "SOFTWARE.",
        ])

    @Property(str, constant=True)
    def version(self):
        return __version__

    # The project's home page, shown on the About page and opened on click.
    #
    # A property rather than a literal in the QML so there is ONE place to change it, and so the
    # packaging metadata can disagree with it in only one spot rather than two.
    # 项目主页，显示在关于页并可点击打开。
    #
    # 用属性而不是 QML 里的字面量，使改动只有"一处"，也让打包元数据即便不一致也只会在一个地方而非
    # 两个地方出现分歧。
    @Property(str, constant=True)
    def repositoryUrl(self):
        return REPOSITORY_URL

    @Slot(str, result=bool)
    def openUrl(self, url):
        # Open a URL in the browser, through the platform layer.
        #
        # The platform layer rather than `QDesktopServices`: opening a URL is an OS action, and
        # `platform/installer.py` is already the one place that knows how each system does it
        # (plus the scheme check that keeps a `file://` URL from turning a link into code
        # execution).
        # 经平台层在浏览器中打开 URL。
        #
        # 用平台层而不是 `QDesktopServices`：打开 URL 是系统动作，而 `platform/installer.py`
        # 已经是唯一知道各系统怎么做的地方（外加方案校验，它防止 `file://` URL 把一次链接点击变成
        # 代码执行）。
        from gifmanager.platform import installer

        result = installer.open_url(str(url or ""))
        if not result.get("ok"):
            self._emit_status(
                self.tr("open_link_failed") + ": " + str(result.get("reason", "")),
                STATUS_NORMAL_MS)
        return bool(result.get("ok"))

    @Property(str, constant=True)
    def platformName(self):
        from gifmanager import platform as platform_layer

        return platform_layer.current().key

    @Property(str, constant=True)
    def platformLabel(self):
        # Human-readable platform plus the INTERPRETER's bitness. `platformName`
        # is `sys.platform` ("win32", "linux", "darwin") - on Windows that string
        # is "win32" even for a 64-bit process, because it names the API family,
        # not the architecture. Showing it raw made the About page look like a
        # 32-bit build. The updater keeps using `platformName`; only the display
        # changes.
        # 供人阅读的平台名加"解释器"位数。`platformName` 是 `sys.platform`
        #（"win32"、"linux"、"darwin"）——Windows 上 64 位进程同样是 "win32"，
        # 因为它命名的是 API 家族而不是架构。直接显示会让关于页看起来像 32 位构建。
        # 更新器仍使用 `platformName`，只改显示。
        import struct

        from gifmanager import platform as platform_layer

        names = {"win32": "Windows", "linux": "Linux", "darwin": "macOS"}
        key = platform_layer.current().key
        bits = struct.calcsize("P") * 8
        return f"{names.get(key, key)} {bits}-bit"

    @Property(str, notify=libraryChanged)
    def status(self):
        return self._status

    def _emit_status(self, message, timeout=0):
        self._status = str(message)
        # The property change and the signal both matter: QML reads `status` to render it and
        # listens to `statusMessage` to arm a timeout.
        #
        # `libraryChanged` is emitted here because THAT is the notify signal `status`
        # declares. Without it the value changed in Python while QML kept rendering the old
        # string: a `Property` with `notify=X` re-evaluates its bindings only when X fires,
        # and `statusMessage` is a different signal that QML uses for the timeout only. The
        # symptom was a status bar frozen on whatever it said first — including a count of 0
        # after switching to a group that has stickers.
        #
        # 属性变更与信号都重要：QML 读取 `status` 来渲染，并监听 `statusMessage` 来武装超时。
        #
        # 在此发出 `libraryChanged`，因为那才是 `status` 声明的 notify 信号。没有它时该取值在
        # Python 侧变了而 QML 继续渲染旧字符串：带 `notify=X` 的 `Property` 只在 X 触发时重新
        # 求值其绑定，而 `statusMessage` 是 QML 仅用于超时的另一个信号。症状是状态栏冻结在它最初
        # 显示的内容上——包括切到有贴纸的分组后仍显示 0 个。
        self.libraryChanged.emit()
        self.statusMessage.emit(self._status, int(timeout))

    @Slot(str, int)
    def showStatus(self, message, timeout=STATUS_NORMAL_MS):
        self._emit_status(message, timeout)

    @Slot(str, str, result=str)
    def browseForFile(self, field, current):
        # Open the platform's file chooser for a settings field, and store the result.
        #
        # # Why the dialog lives here and the storage does not
        #
        # `QFileDialog` is a `QtWidgets` class, so it can only be reached from a front-end
        # layer. Returning the chosen path and writing it to the setting keeps the
        # decision ("which field") in QML and the mechanism here, and it means the QML side
        # needs no knowledge of Qt Widgets.
        #
        # # An empty result is not an error
        #
        # Cancelling returns "" and writes NOTHING. Writing "" would silently clear a
        # configured path — a cancel must not be destructive.
        #
        # 为某个设置字段打开平台的文件选择器并存储结果。
        #
        # # 为什么对话框在这里而存储不在
        #
        # `QFileDialog` 是 `QtWidgets` 类，因此只能从前端层到达。返回所选路径并把写入设置留给
        # 调用方，使"选择哪个字段"的决定留在 QML、机制留在此处，也意味着 QML 侧无需了解
        # Qt Widgets。
        #
        # # 空结果不是错误
        #
        # 取消返回 "" 并且"什么都不写"。写 "" 会静默清空一个已配置的路径——取消绝不能有破坏性。
        from PySide6.QtWidgets import QFileDialog

        # The filter is built from the field so a future field with a different file type
        # does not need a new slot. `All files` is always last, because a chooser that
        # hides an executable the user knows exists reads as broken.
        # 过滤器按字段构建，使未来类型不同的字段无需新槽。`All files` 总在最后，因为一个隐藏了
        # 用户明知存在的可执行文件的选择器读起来像坏了。
        if field == "ffmpeg_path":
            filters = self.tr("filter_executables") + ";;" + self.tr("filter_all_files")
        else:
            filters = self.tr("filter_all_files")

        chosen, _selected = QFileDialog.getOpenFileName(
            None, self.tr("choose_file"), current or "", filters)
        chosen = (chosen or "").strip()
        if not chosen:
            self._emit_status(self.tr("no_file_chosen"))
            return ""
        self._settings_model.setValue(field, chosen)
        self._emit_status(self.tr("file_chosen") + ": " + chosen)
        return chosen

    @Slot(str, str, str)
    def requestDialog(self, kind, title, body):
        # Asks QML to present a dialog rather than creating one here: a Qt Widgets
        # dialog would be styled by QSS and would not match the QML interface.
        # 请求 QML 呈现对话框，而不是在此创建：Qt Widgets 对话框会由 QSS 定样式，与 QML
        # 界面不匹配。
        self.dialogRequested.emit(str(kind), str(title), str(body))

    @Slot()
    def ensureGpuProbe(self):
        # Probe once, when the settings window opens. The adapter list is already
        # available synchronously from the registry; this call adds the per-process
        # usage that needs PowerShell, so the section is useful without the user
        # having to press "detect".
        # 设置窗口打开时探测一次。适配器列表已经能同步从注册表取到；这次调用补充需要
        # PowerShell 的按进程使用情况，使用户不必先按"检测"就能看到有用的信息。
        if self._gpu_probe_done or self._gpu_probe_running:
            return
        self.detectGpu()

    @Slot()
    def detectGpu(self):
        # Enumerate adapters and this process's GPU usage OFF the GUI thread.
        #
        # The original Widgets dialog froze for up to 12 seconds on this button; the
        # probe here is the same PowerShell/CIM query, so it must not run on the
        # thread that paints the window.
        # 在 GUI 线程"之外"枚举适配器并查询本进程的 GPU 使用情况。
        #
        # 原 Widgets 对话框在这个按钮上最多冻结 12 秒；这里的探测是同样的
        # PowerShell/CIM 查询，因此绝不能跑在绘制窗口的线程上。
        if self._gpu_probe_running:
            return
        self._gpu_probe_running = True
        self._emit_status(self.tr("gpu_detecting"), STATUS_LONG_MS)

        def work():
            try:
                info = self._adapter.backend.gpu_adapters(include_process=True)
            except Exception:
                log.exception("gpu: the background probe failed")
                info = {"installed": [], "process": []}
            # Emitting from this thread is safe: the receiver lives in the GUI
            # thread, so Qt queues the delivery.
            # 从本线程发射是安全的：接收者位于 GUI 线程，Qt 会排队投递。
            self.gpuProbeFinished.emit(info)

        import threading

        threading.Thread(target=work, name="GpuProbe", daemon=True).start()

    def _apply_gpu_probe(self, info):
        self._gpu_probe_running = False
        self._gpu_probe_done = True
        installed = [str(name) for name in (info or {}).get("installed", [])]
        self._settings_model.refreshGpu()
        if installed:
            self._emit_status(
                self._t("gpu_adapters_found", list=" / ".join(installed)),
                STATUS_NORMAL_MS)
        else:
            self._emit_status(self._t("gpu_adapters_none"), STATUS_LONG_MS)

    @Property(QObject, constant=True)
    def updater(self):
        # Exposed as a QML property. A plain Python attribute (`self.updater`) is
        # NOT automatically visible to QML, which is why `app.updater` evaluated
        # to undefined and the About page could not bind to its state.
        # 作为 QML 属性暴露。普通 Python 属性（`self.updater`）不会自动对 QML 可见，
        # 这正是 `app.updater` 求值为 undefined、关于页无法绑定其状态的原因。
        return getattr(self, "_updater", None)

    @Slot(str)
    def logDrag(self, message):
        # QML cannot write to this application's log directly; this narrow slot
        # makes drag aborts and OS hand-offs visible in the runtime log instead of
        # leaving "the drag sometimes does nothing" with no evidence.
        # QML 无法直接写入本应用的日志；这个窄槽让拖拽中止与系统交接出现在运行日志里，
        # 而不是让"拖拽有时没反应"毫无证据。
        log.info("drag: %s", str(message))

    @Slot()
    def checkForUpdates(self):
        # Manual "check for updates" from the About page. The About page binds
        # directly to `updater`, so this slot is a thin convenience for any other
        # QML caller; there is no modal dialog to raise any more.
        # 关于页的手动"检查更新"。关于页直接绑定 `updater`，因此本槽只是供其他 QML
        # 调用方使用的便捷入口；已经没有需要抬起的模态对话框。
        updater = getattr(self, "updater", None)
        if updater is not None:
            updater.check(True)

    @Slot()
    def importStickers(self):
        # Begin an import into the CURRENT group.
        #
        # Refused rather than attempted when the current group cannot hold images,
        # because the store would return zero imported files and the user would see a
        # silent no-op. QML calls `canImportHere` first to offer a target group
        # instead of a dead button.
        # 向"当前"分组导入。
        #
        # 当前分组放不下图片时明确拒绝而不是尝试，因为存储层会返回导入零个文件，用户会看到
        # 静默的空操作。QML 先调用 `canImportHere` 以提供目标分组选择，而不是一个死按钮。
        if not self.canImportHere():
            self.requestDialog("info", self.tr("import_stickers"),
                               self.tr("import_needs_image_group"))
            return
        self.requestDialog("import", self.tr("import_stickers"), "")

    @Slot(result=bool)
    def canImportHere(self):
        # True when the current view can receive image files.
        #
        # The All view maps to a real group when the library has one, so importing
        # while "All" is selected targets that group rather than being disabled for
        # the most common state a user is in.
        # 当前视图能接收图片文件时为 True。
        #
        # 当图库中存在真实分组时，"全部"视图会映射到那个分组，因此在选中"全部"时导入会
        # 以该分组为目标，而不会因为这是用户最常见的状态而被禁用。
        return self._import_target_group() is not None

    @Slot(result="QVariantList")
    def importTargets(self):
        # Image groups the import can go to. The ALL view is EXCLUDED: it
        # aggregates the other groups and is not a place anything can be stored
        # into — offering it here is what made imports seem to "land in 全部".
        # 导入可去的图片分组。“全部”被排除：它聚合其余分组，不是任何东西的存放地
        # ——把它列在这里正是导入看起来“落进全部”的原因。
        all_id = self._adapter.backend.store._all_group_id()
        return [{"id": group["id"], "name": group["name"]}
                for group in self._adapter.groups()
                if group["type"] == "image" and group["id"] != all_id]

    def _import_target_group(self):
        # The group an import should use.
        #
        # The selected group wins when it can hold images. A selected group that
        # CANNOT hold images is a REFUSAL, not a redirect: the first version fell
        # back to the first image group, so importing while a text group was selected
        # silently wrote the files into an unrelated group. The test caught it —
        # `canImportHere` was true for a text group and the import landed in "全部".
        #
        # The All view is the one case that resolves to another group, because it is
        # not a real group at all: it has no type, and a user sitting in "All" means
        # "the library", so the first image group is the reasonable target.
        #
        # 导入应使用的分组。
        #
        # 选中的分组能放图片时以它为准。选中了"不能"放图片的分组是"拒绝"而非改道：第一版
        # 回退到第一个图片分组，于是在选中文字分组时导入会把文件静默写进一个无关的分组。测试
        # 抓到了它——`canImportHere` 对文字分组返回 true，而导入落进了"全部"。
        #
        # "全部"视图是唯一会解析到其他分组的情形，因为它根本不是真实分组：它没有类型，而用户
        # 停在"全部"意味着"整个图库"，因此第一个图片分组是合理的目标。
        group_id = self._groups.currentId
        if group_id >= 0:
            group = self._adapter.store.get_group(group_id)
            if group is None:
                return None
            return group if group["type"] == "image" else None
        # The All view resolves to the DEFAULT group, not to "the first image group".
        #
        # "All" is an aggregation rather than a place, so an import made while it is selected
        # has to land somewhere real - and the place a user means is the default group, which
        # is the one the library treats as its home. Taking the first group in whatever order
        # the store returns happened to work only while "默认" was also first; renaming or
        # reordering groups silently redirected imports into an unrelated one.
        # "全部"视图解析到"默认"分组，而不是"第一个图片分组"。
        #
        # "全部"是聚合而非存放地，因此在它被选中时发起的导入必须落到某个真实分组——而用户所指的
        # 地方就是默认分组，那是素材库视为归宿的那一个。按存储返回的顺序取第一个分组只在"默认"恰好
        # 也排在第一个时才有效；重命名或重排分组会静默地把导入改道到一个无关分组。
        default_id = self._adapter.store.default_group_id()
        if default_id is not None:
            group = self._adapter.store.get_group(default_id)
            if group is not None and group["type"] == "image":
                return group
        # If the default group is unusable (deleted, or a text group), fall back to the first
        # image group rather than refusing: the user asked to import and there IS a place.
        # 若默认分组不可用（已删除，或是文字分组），回退到第一个图片分组而不是拒绝：用户要求导入，
        # 而确实有地方可放。
        for group in self._adapter.groups():
            if group["type"] == "image":
                return group
        return None

    @Slot("QStringList", result="QVariantMap")
    def importFiles(self, paths):
        return self.importFilesInto(paths, -1)

    @Slot("QStringList", int, result="QVariantMap")
    def importFilesInto(self, paths, group_id):
        # Start an import of the given paths INTO a chosen group. The dialog's
        # picker decides the target; `group_id < 0` falls back to the previous
        # behaviour (the selected group, or the first image group from All).
        # Returns a small report so the caller can tell "refused" from "started".
        # 把给定路径导入"所选分组"。对话框的选择器决定目标；`group_id < 0` 回退为旧
        # 行为（当前分组，或"全部"视图下的第一个图片分组）。返回一份小报告，使调用
        # 方能区分"被拒绝"与"已开始"。
        if group_id is not None and group_id >= 0:
            group = self._adapter.store.get_group(int(group_id))
            if group is None or group["type"] != "image":
                self._emit_status(self.tr("import_needs_image_group"),
                                  STATUS_NORMAL_MS)
                return {"started": False, "reason": "no-group"}
        else:
            group = self._import_target_group()
        if group is None:
            self._emit_status(self.tr("import_needs_image_group"), STATUS_NORMAL_MS)
            return {"started": False, "reason": "no-group"}
        if not paths:
            return {"started": False, "reason": "empty"}
        started = self._importer.start(list(paths), group["id"],
                                      self._adapter.settings.auto_convert_gif)
        if started:
            self._emit_status(
                self._t("import_started",
                        group=self.groupDisplayName(group["id"]),
                        count=len(paths)),
                STATUS_NORMAL_MS)
        return {"started": bool(started), "reason": "" if started else "refused",
                "groupId": group["id"], "groupName": group["name"]}

    @Slot(result="QVariantList")
    def qqEmojiAccounts(self):
        # The QQ accounts this machine can import from, as data for the import
        # dialog. Empty on any platform without QQ (the layout is a Windows fact),
        # which is why the dialog hides the section instead of showing an empty box.
        # 本机可导入的 QQ 账号，作为导入对话框的数据。没有 QQ 的平台上为空（该目录布局
        # 是 Windows 的事实），因此对话框隐藏这一段，而不是显示一个空框。
        from gifmanager import platform as platform_layer

        try:
            return list(platform_layer.qq_emoji_accounts())
        except Exception:
            log.exception("import: the QQ scan failed")
            return []

    @Slot(str, int, result="QVariantMap")
    def importQqEmoji(self, folder, group_id):
        # Import one QQ account's personal emoji folder into a group.
        #
        # The folder goes through the normal import path, so duplicate detection,
        # conversion, progress and cancellation are the same code that a file
        # selection uses - the only QQ-specific part is where the files are found.
        # 把一个 QQ 账号的个人表情目录导入某个分组。
        #
        # 该目录走常规导入路径，因此查重、转换、进度与取消都是文件选择所用的同一套代码——
        # 唯一 QQ 特有的部分只是"文件在哪里"。
        import os

        path = str(folder or "")
        if not path or not os.path.isdir(path):
            self._emit_status(self.tr("import_qq_none"), STATUS_NORMAL_MS)
            return {"started": False, "reason": "missing"}
        return self.importFilesInto([path], int(group_id))

    @Slot(result=str)
    def importFileFilter(self):
        # The file-dialog filter string, from the same table the importer uses.
        # 文件对话框过滤字符串，来自导入器所用的同一张表。
        return self._importer.filter

    # NO parameter in the decorator. It used to say `@Slot(int, result=int)` while taking no
    # argument, and
    # QML calls it with none: every open of the import dialog logged
    #     ImportDialog.qml:210: Error: Insufficient arguments
    # and the preset group was never applied.
    # 装饰器里"没有"参数。它过去写作 `@Slot(int, result=int)` 却不接受参数，而 QML 用零个参数调用：每次打开
    # 导入对话框都会记录
    #     ImportDialog.qml:210: Error: Insufficient arguments
    # 于是预选分组从未生效。
    @Slot(result=int)
    def currentImportGroupId(self):
        # The group the import dialog should preselect: the one the library is
        # showing when it holds images, otherwise the first image group.
        # 导入对话框应预选的分组：表情库正在显示且能放图片的那个，否则是第一个图片分组。
        group = self._import_target_group()
        return -1 if group is None else int(group["id"])

    @Slot("QUrl", result=str)
    def urlToPath(self, url):
        # A `file://` URL as a filesystem path.
        #
        # QML's dialogs hand back URLs, and passing one straight to the store would
        # make every path look un-importable — the failure mode is "zero files
        # imported", not an error, which is why this conversion is explicit.
        # 把 `file://` URL 转为文件系统路径。
        #
        # QML 的对话框交回 URL，把它直接交给存储层会让每个路径看起来都不可导入——失败形态是
        # "导入零个文件"而不是报错，因此这个转换是显式的。
        if hasattr(url, "toLocalFile"):
            path = url.toLocalFile()
            if path:
                return path
            # A `file://` URL Qt will not map is usually a UNC or a path with a
            # host component; trimming the scheme is the best remaining guess and
            # beats returning an empty string the store would silently skip.
            # 一个 Qt 无法映射的 `file://` URL 通常是 UNC 或带主机名的路径；去掉 scheme 是
            # 余下最好的猜测，也强过返回一个存储层会静默跳过的空字符串。
            text = url.toString()
            return text[7:] if text.startswith("file://") else text
        return str(url or "")

    @Slot(str, result=str)
    def fileNameOf(self, path):
        # The basename, for a compact "you selected this" label.
        # 基名，用于紧凑的"你选择了这个"标签。
        import os

        return os.path.basename(str(path or "").rstrip("/\\")) or str(path or "")

    @Slot(int, result=str)
    def selectedCountLabel(self, count):
        # "N selected", through `_t` rather than `trArgs`.
        #
        # A dedicated slot with a plain `int` argument replaces passing a JSON object
        # to `trArgs` from QML: that call raised "Insufficient arguments" at the call
        # site, and a typed slot cannot fail that way.
        # "已选择 N 项"，经 `_t` 而非 `trArgs`。
        #
        # 用一个参数为普通 `int` 的专用槽，取代从 QML 向 `trArgs` 传 JSON 对象：后者在调用
        # 处抛了 "Insufficient arguments"，而带类型的槽不会以那种方式失败。
        return self._t("import_selected_count", count=int(count))

    @Slot(result="QVariantList")
    def shortcuts(self):
        # Documented key bindings, so the help page and the actual bindings cannot
        # disagree: both read this list. The list names exactly what the QML shell
        # binds — plus the GLOBAL hotkey, whose sequence follows the setting.
        # 已记录的按键绑定，使帮助页与实际绑定不会不一致：两者读取同一列表。列表列出的
        # 恰是 QML 外壳的绑定——外加跟随设置的全局热键。
        rows = [
            {"keys": "Ctrl+F", "label": self.tr("search_placeholder")},
            {"keys": "Ctrl+C", "label": self.tr("copy")},
            {"keys": "Ctrl+A", "label": self.tr("select_all_cards")},
            {"keys": "Delete", "label": self.tr("edit_delete")},
            {"keys": "F1", "label": self.tr("settings")},
            {"keys": "Ctrl+Q", "label": self.tr("quit")},
        ]
        hotkey = getattr(getattr(self, "hotkey", None), "sequence", "") or ""
        if hotkey:
            rows.insert(0, {"keys": hotkey,
                            "label": self.tr("hotkey_group")})
        return rows

    @Property("QVariantList", notify=settingsChanged)
    def shortcutList(self):
        # The same rows as `shortcuts()`, exposed as a NOTIFYING property.
        #
        # The settings window's preview table bound `model: app.shortcuts()`, i.e. a method CALL. A
        # binding that calls a method has no dependency to re-evaluate on, so the table was computed
        # once when the row was built and never updated: changing the global hotkey left the preview
        # showing the old sequence, which is the reported bug.
        #
        # A property with `notify=settingsChanged` gives the binding something to react to, and
        # committing the hotkey already emits that signal.
        # 与 `shortcuts()` 相同的行，但以"带通知"的属性暴露。
        #
        # 设置窗口的预览表绑定的是 `model: app.shortcuts()`，也就是一次"方法调用"。调用方法的绑定没有
        # 可依赖的求值依据，因此该表在行构建时算过一次就再没更新：改掉全局热键后预览仍显示旧序列，
        # 这正是用户报告的缺陷。
        #
        # 带 `notify=settingsChanged` 的属性给了绑定一个可响应的事件，而提交热键本身就会发出该信号。
        return self.shortcuts()

    @Slot(str, "QVariant", result=bool)
    def setSettingNow(self, field, value):
        # Write one setting and apply it IMMEDIATELY, without waiting for 应用/确定.
        #
        # Used by controls whose change has a visible, immediate consequence: the global hotkey (the
        # preview list and the registered key should follow at once) and the colour scheme (the
        # whole
        # window should repaint at once). Drafting those and waiting for a button press means the
        # user
        # sees no feedback and assumes the change was ignored.
        #
        # It goes through `SettingsModel.commitValue`, which applies this single field while leaving
        # any
        # other pending edit untouched.
        # 写入一个设置并"立即"应用，不等"应用/确定"。
        #
        # 供那些改动有可见即时后果的控件使用：全局热键（预览列表与已注册的键都该立刻跟随）与配色方案
        # （整个窗口该立刻重绘）。把它们做成草稿等待按钮，会让用户看不到任何反馈、以为改动被忽略了。
        #
        # 它走 `SettingsModel.commitValue`，只应用这一个字段，不触碰任何其他待定编辑。
        try:
            self._settings_model.commitValue(field, value)
            return True
        except Exception:
            log.exception("settings: applying %r immediately failed", field)
            return False

    # ---- translation / 翻译 ----------------------------------------------

    @Slot(str, result=str)
    def tr(self, key):
        # No `**kwargs`: a PySide6 `Slot` cannot accept keyword arguments from
        # QML, and declaring one would make the slot fail to register. Placeholder
        # substitution goes through `trArgs`.
        # 不接受 `**kwargs`：PySide6 的 `Slot` 无法从 QML 接收关键字参数，声明它会导致
        # 槽注册失败。占位符替换走 `trArgs`。
        return self._adapter.tr(key)

    @Slot(str, str, result=str)
    def trArgs(self, key, arguments):
        # `arguments` is a JSON object of placeholders, which is the portable way to
        # pass a variable set of named arguments through a QML slot.
        # `arguments` 是占位符的 JSON 对象，这是经 QML 槽传递可变具名参数的可移植方式。
        import json

        try:
            kwargs = json.loads(arguments) if arguments else {}
        except (TypeError, ValueError):
            kwargs = {}
        if not isinstance(kwargs, dict):
            kwargs = {}
        try:
            return self._adapter.tr(key, **kwargs)
        except Exception:
            return self._adapter.tr(key)

    @Slot(result=int)
    def currentGroupId(self):
        # The selected group's id, or -1 for the All view.
        #
        # Exposed because QML's `groups.currentId` is the model's own property and the
        # dialogs ask the BRIDGE which group a group operation should target — keeping
        # one answer to that question instead of two that can disagree.
        # 选中分组的 id，"全部"视图时为 -1。
        #
        # 暴露它是因为 QML 的 `groups.currentId` 是模型自身的属性，而对话框向"桥"询问分组操作
        # 应对准哪个分组——让这个问题只有一个答案，而不是两个可能不一致的。
        return int(self._groups.currentId)

    # ---- teardown / 退出 -------------------------------------------------

    @Slot()
    def quit(self):
        # Save the geometry on EVERY exit path.
        #
        # The window's `onClosing` handler is the only other writer, and it runs only
        # when the title-bar ✕ is used; the tray's "quit" and Ctrl+Q call this slot
        # directly, so a user who dragged the window and then quit from the tray got
        # the previous position back on the next launch.
        # 在"每一条"退出路径上保存几何。
        #
        # 窗口的 `onClosing` 处理器是另一个写入者，而它只在用标题栏 ✕ 时运行；托盘的"退出"
        # 与 Ctrl+Q 直接调用本槽，于是拖动过窗口、再从托盘退出的用户下次会拿到旧位置。
        self._save_window_geometry()
        app = QGuiApplication.instance()
        if app is not None:
            app.quit()

    def _save_window_geometry(self):
        window = self._window
        if window is None:
            return
        try:
            self.saveWindowGeometry({
                "x": int(window.x()),
                "y": int(window.y()),
                "width": int(window.width()),
                "height": int(window.height()),
            })
        except RuntimeError:
            # The QML window may already be gone during teardown.
            # 拆除期间 QML 窗口可能已经不存在。
            pass


__all__ = ["BackendBridge", "STATUS_BRIEF_MS", "STATUS_LONG_MS",
           "STATUS_NORMAL_MS"]
