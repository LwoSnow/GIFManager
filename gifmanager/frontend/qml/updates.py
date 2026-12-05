"""Update service: check, download and install, with progress QML can bind to.

`core/updater.py` does the work and knows nothing about a toolkit. This exposes it as
properties and slots, and it makes two things explicit that a UI is tempted to hide:

* **the check is not a signature check.** The manifest carries a SHA-256, which proves
  the download arrived intact and proves NOTHING about who published it. The service
  reports `signed` so the interface can say which of the two it is.
* **a source checkout cannot update itself.** There is no installed artefact to
  replace, so `canSelfUpdate` is false and the interface shows why instead of offering
  a button that would fail.

`core/updater.py` 做实际工作且对工具包一无所知。本模块把它暴露为属性与槽，并明确两件界面容易
掩盖的事：

* **检查不是签名校验。** 清单携带一个 SHA-256，它证明下载完好无损，而对"是谁发布的"毫无证明。
  服务报告 `signed`，使界面能说明它属于两者中的哪一个。
* **源码目录无法自我更新。** 没有已安装的产物可替换，因此 `canSelfUpdate` 为 false，界面说明
  原因，而不是提供一个会失败的按钮。
"""
import logging

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from gifmanager.core import updater as updater_core

log = logging.getLogger("GIFManager")

# The timer interval this service uses. Declared here rather than imported from the
# importer: the two are unrelated concerns, and reaching across modules for a constant
# is how a "shared" module grows a dependency on an unrelated one.
# 本服务使用的定时器间隔。在此声明而非从导入器导入：两者是不相关的关注点，而跨模块取一个常量
# 正是"共享"模块长出一个对无关模块的依赖的方式。
TIMER_INTERVAL_MS = 0

# A check on startup is polite; a check on every startup is noise. The result is cached
# for a day, and a manual check ignores the cache.
# 启动时检查一次是礼貌的；每次启动都检查是噪音。结果缓存一天，手动检查忽略缓存。
CHECK_CACHE_SECONDS = 24 * 60 * 60

# The first automatic check is DELAYED, because a startup-time network request competes
# with loading the interface and, on a slow connection, delays the first paint.
# 首次自动检查是"延迟"的，因为启动时的网络请求会与加载界面争抢，并在慢速连接上拖延首帧。
STARTUP_CHECK_DELAY_MS = 8000


class UpdateService(QObject):
    # Check, download and install an update.
    #
    # Progress and the last result are PROPERTIES so QML binds to them: a signal-only
    # design would need a handler writing each value into a local property, which is the
    # hand-rolled refresh this whole front-end avoids.
    # 检查、下载并安装更新。
    #
    # 进度与最后一次结果是"属性"，使 QML 绑定到它们：纯信号设计需要一个处理器把每个取值写进
    # 本地属性，而这正是整个前端所避免的手工刷新。
    stateChanged = Signal()
    checkFinished = Signal("QVariantMap")
    installFinished = Signal("QVariantMap")
    # A deliberate, user-visible announcement that a newer release exists. Separate
    # from `checkFinished` because that signal also fires for "no update" and for
    # failures, and a tray balloon for either of those would be noise. Named
    # `updateFound` rather than `updateAvailable`, which is already the boolean
    # PROPERTY the dialog binds to.
    # 一个刻意、用户可见的"存在更新版本"通告。与 `checkFinished` 分开，因为后者在"无更新"
    # 与失败时也会发出，而这两者弹托盘气泡都会是噪音。命名 `updateFound` 而不是
    # `updateAvailable`——后者已经是对话框绑定的布尔"属性"。
    updateFound = Signal("QVariantMap")
    # A background operation failed after `check`/`download` had already
    # returned, so the reason has to reach the interface as a signal.
    # 后台操作在 `check`/`download` 已返回之后失败，因此原因必须经信号到达界面。
    actionFailed = Signal(str)

    # Results of the worker-thread operations. Emitted from the pool thread and
    # delivered to this object's slots through Qt's queued connection, which is
    # what keeps the actual network work off the GUI thread: a synchronous
    # `check` could freeze the interface for up to the 10 s manifest timeout,
    # a synchronous `download` for up to the 120 s read timeout, with every
    # progress update queued behind the blocking call and therefore invisible.
    # 工作线程操作的结果。从线程池线程发出，经 Qt 的队列连接投递到本对象的槽——这正是把
    # 真正的网络工作留在 GUI 线程之外的原因：同步的 `check` 会让界面最长冻结 10 秒的清单
    # 超时，同步的 `download` 最长冻结 120 秒的读取超时，而期间每一次进度更新都排在阻塞
    # 调用之后、因而不可见。
    #
    # Declared as CLASS attributes: `Signal(...)` is a descriptor and only becomes a
    # connectable signal when it is a class attribute (an instance attribute is the
    # raw `Signal` object, and `.connect` does not exist on it).
    # 声明为"类"属性：`Signal(...)` 是描述符，只有作为类属性时才成为可连接的信号
    # （实例属性只是裸 `Signal` 对象，其上没有 `.connect`）。
    _checkDone = Signal(object)
    _downloadDone = Signal(object)

    def __init__(self, backend, platform_key="", parent=None):
        super().__init__(parent)
        self._backend = backend
        self._platform_key = platform_key
        # idle | checking | downloading | ready / 空闲 | 检查中 | 下载中 | 就绪
        self._phase = "idle"
        self._received = 0
        self._total = 0
        self._error = ""
        self._info = {}
        # `None` means "never checked in this process". A float 0.0 could not be
        # used with `time.monotonic()`: monotonic is TIME SINCE BOOT on every
        # platform, so `monotonic() - 0.0 < CHECK_CACHE_SECONDS` was true for the
        # first 24 hours of uptime and the automatic check was skipped on almost
        # every launch.
        # `None` 表示"本进程从未检查过"。不能把浮点 0.0 与 `time.monotonic()` 相减：
        # monotonic 在各平台上都是"开机时长"，因此 `monotonic() - 0.0 < 86400` 在开机后的
        # 前 24 小时恒为真，自动检查在几乎所有启动中都被跳过。
        self._checked_at = None
        self._closed = False
        self._pool = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(TIMER_INTERVAL_MS)
        self._checkDone.connect(self._on_check_done)
        self._downloadDone.connect(self._on_download_done)

    # ---- worker plumbing / 工作线程接线 ----------------------------------

    def _start_job(self, work):
        # Run `work` on a private one-thread pool, serialising update operations.
        # 在私有单线程池上运行 `work`，使更新操作串行化。
        if self._pool is None:
            from PySide6.QtCore import QThreadPool, QRunnable

            self._pool = QThreadPool(self)
            self._pool.setMaxThreadCount(1)

            class _Job(QRunnable):
                def __init__(self, function):
                    super().__init__()
                    self._function = function

                def run(self):
                    try:
                        self._function()
                    except Exception:
                        log.exception("update: the worker raised")

            self._job_type = _Job
        self._pool.start(self._job_type(work))

    def shutdown(self):
        # Stop the delayed check and wait briefly for a running operation.
        # 停止延迟检查，并短暂等待正在运行的操作。
        self._closed = True
        self._timer.stop()
        pool = self._pool
        if pool is not None:
            try:
                pool.clear()
                pool.waitForDone(3000)
            except RuntimeError:
                pass

    # ---- state / 状态 ----------------------------------------------------

    @Property(str, notify=stateChanged)
    def phase(self):
        return self._phase

    @Property(bool, notify=stateChanged)
    def busy(self):
        return self._phase in ("checking", "downloading")

    @Property(int, notify=stateChanged)
    def received(self):
        return self._received

    @Property(int, notify=stateChanged)
    def total(self):
        return self._total

    @Property(int, notify=stateChanged)
    def size(self):
        # The manifest's declared download size before a transfer starts; the
        # About page shows it in "new version available" without waiting for the
        # first progress callback.
        # 传输开始前清单声明的下载大小；关于页在"发现新版本"时即可显示，无需等待首次
        # 进度回调。
        return int(self._info.get("size") or 0)

    @Property(float, notify=stateChanged)
    def fraction(self):
        if not self._total:
            return 0.0
        return min(1.0, self._received / self._total)

    @Property(str, notify=stateChanged)
    def error(self):
        return self._error

    @Property(str, notify=stateChanged)
    def currentVersion(self):
        return updater_core.current_version()

    @Property(str, notify=stateChanged)
    def latestVersion(self):
        return str(self._info.get("latest") or "")

    @Property(str, notify=stateChanged)
    def notes(self):
        return str(self._info.get("notes") or "")

    @Property(str, notify=stateChanged)
    def published(self):
        return str(self._info.get("published") or "")

    @Property(bool, notify=stateChanged)
    def updateAvailable(self):
        return bool(self._info.get("ok"))

    @Property(bool, notify=stateChanged)
    def checked(self):
        return bool(self._info)

    @Property(bool, notify=stateChanged)
    def signed(self):
        # True when the manifest carried a signature.
        #
        # Exposed rather than assumed so the interface can distinguish "verified intact"
        # from "verified authentic" — a distinction the previous phrasing ("we check the
        # hash") quietly erased.
        # 清单携带签名时为 True。
        #
        # 暴露而非假定，使界面能区分"已验证完好"与"已验证真实"——此前的措辞（"我们检查了
        # 哈希"）悄悄抹掉了这一区别。
        return bool(self._info.get("signed"))

    @Property(bool, notify=stateChanged)
    def canSelfUpdate(self):
        return bool(self._can_self_update().get("ok"))

    @Property(str, notify=stateChanged)
    def selfUpdateReason(self):
        return str(self._can_self_update().get("reason") or "")

    @Property(str, notify=stateChanged)
    def manifestUrl(self):
        return updater_core.manifest_url()

    @Property(bool, notify=stateChanged)
    def staged(self):
        return bool(self._staged_path) if hasattr(self, "_staged_path") else False

    def _can_self_update(self):
        # Asked of the PLATFORM layer, because whether this build can replace itself is a
        # platform fact: a source checkout cannot anywhere, and Linux cannot even when
        # frozen because the package manager owns the files.
        # 向"平台层"询问，因为本构建能否替换自身是平台事实：源码目录在任何平台上都不能，而
        # Linux 即使冻结也不能，因为包管理器拥有那些文件。
        cached = getattr(self, "_self_update", None)
        if cached is None:
            from gifmanager.platform import installer

            cached = installer.can_self_update()
            self._self_update = cached
        return cached

    def _set_phase(self, phase, error=""):
        self._phase = phase
        self._error = error
        self.stateChanged.emit()

    # ---- checking / 检查 -------------------------------------------------

    @Slot()
    def start(self):
        # Schedule the delayed automatic check, once - and only when the user asked
        # for automatic checks.
        #
        # This used to start unconditionally, which made the setting a lie: the switch
        # said "off" (its default) while the application still made a network request
        # eight seconds after every launch. A switch that does not switch anything is
        # worse than no switch, because it also removes the user's ability to say no.
        # 安排延迟的自动检查，只一次——并且只在用户要求自动检查时。
        #
        # 它过去无条件启动，使该设置成为谎言：开关显示"关"（它的默认值），而程序仍在每次
        # 启动八秒后发起网络请求。一个不切换任何东西的开关比没有开关更糟，因为它同时剥夺了
        # 用户说"不"的能力。
        if getattr(self, "_started", False):
            return
        self._started = True
        self._timer.timeout.connect(self._auto_check)
        if self.auto_update_enabled():
            self._timer.start(STARTUP_CHECK_DELAY_MS)
        else:
            log.info("update: automatic checks are off in the settings")

    def auto_update_enabled(self):
        # The stored preference, read through the backend so it follows the applied
        # settings rather than a snapshot taken at construction.
        # 存储的偏好，经后端读取，因此它跟随"已应用"的设置而不是构造时的快照。
        try:
            return bool(self._backend.settings.auto_update)
        except Exception:
            log.exception("update: cannot read the automatic-check setting")
            return False

    @Slot()
    def apply_auto_update_setting(self):
        # Honour a change made while the process is already running: switching the
        # option on schedules the first check, switching it off cancels a pending one.
        # 尊重进程已在运行时做出的变更：打开开关会安排首次检查，关闭则取消待定的检查。
        if self._closed:
            return
        if not self.auto_update_enabled():
            self._timer.stop()
            return
        if self._checked_at is None and not self._timer.isActive() and not self.busy:
            self._timer.start(STARTUP_CHECK_DELAY_MS)

    def _auto_check(self):
        # Skip when the cache is fresh, so restarting the application five times does
        # not mean five network requests.
        # 缓存在有效期内时跳过，使重启应用五次不意味着五次网络请求。
        import time

        if self._closed:
            return
        if not self.auto_update_enabled():
            return
        if self._checked_at is not None and (
                time.monotonic() - self._checked_at < CHECK_CACHE_SECONDS):
            return
        self.check(force=False)

    @Slot(bool)
    def check(self, force=True):
        # Start a manifest check in the background and return IMMEDIATELY.
        #
        # This used to call `check_for_update()` on the GUI thread. That is a
        # blocking HTTP request with a 10 s timeout: the event loop did not run
        # for its duration, so the `busy` indicator the dialog binds to could not
        # even be painted, and the window was reported as "not responding" on a
        # slow connection. The result now arrives through `_checkDone`, which Qt
        # queues back onto the GUI thread.
        # 在后台启动清单检查并"立即"返回。
        #
        # 它过去在 GUI 线程上调用 `check_for_update()`。那是一次带 10 秒超时的阻塞 HTTP
        # 请求：其持续期间事件循环不运行，因此对话框绑定的 `busy` 指示器连绘制都做不到，而在
        # 慢速连接上窗口会被报告为"未响应"。结果现在经 `_checkDone` 到达，由 Qt 排队回 GUI
        # 线程。
        if self.busy or self._closed:
            return
        self._set_phase("checking")
        self._start_job(self._run_check)

    def _run_check(self):
        # Pool thread. Never touches QWidget/QML state directly.
        # 线程池线程。绝不直接触碰 QWidget/QML 状态。
        try:
            result = updater_core.check_for_update(
                platform_key=self._platform_key)
        except Exception as exc:
            # The core is written not to raise, so reaching here means a bug rather
            # than a network problem — which is exactly why it must not take the
            # application down.
            # 核心层被写成不抛异常，因此到这里意味着一个缺陷而非网络问题——这正是它绝不能拖垮
            # 应用的原因。
            log.exception("update: the check raised")
            result = {"state": updater_core.STATE_UNREACHABLE, "ok": False,
                      "reason": str(exc)}
        self._checkDone.emit(dict(result))

    @Slot(object)
    def _on_check_done(self, result):
        # GUI thread. Declared as a slot so PySide knows the receiver context and
        # the worker thread's emission is QUEUED here instead of running inline.
        # GUI 线程。声明为槽，使 PySide 知道接收方上下文，从而把工作线程的发出"排队"到此，
        # 而不是就地执行。
        import time

        self._checked_at = time.monotonic()
        self._info = dict(result)
        state = result.get("state", "")
        if result.get("ok"):
            self._set_phase("ready")
            # Announce it once, here, so both front-ends get the same event and a
            # hidden window still tells the user through the tray.
            # 在此宣告一次，使两个前端得到同一事件，并且窗口隐藏时仍能经托盘告知用户。
            self.updateFound.emit(dict(result))
        elif state == updater_core.STATE_NO_UPDATE:
            self._set_phase("idle")
        else:
            self._set_phase("idle", str(result.get("reason") or "the check failed"))
        self.checkFinished.emit(dict(result))

    # ---- downloading / 下载 ----------------------------------------------

    @Slot(result="QVariantMap")
    def download(self):
        # Download the update the last check found, in the background.
        #
        # Refused when no update is known, because downloading "whatever the manifest
        # last said" without a check is how a stale URL gets fetched.
        #
        # Returns `{"ok": True, "started": True}` once the job is running; a failure
        # DURING the download arrives through `actionFailed` (the dialog used to read
        # a synchronous return value, which is no longer possible now that the 120 s
        # transfer does not block the GUI thread).
        # 下载上次检查发现的更新，在后台进行。
        #
        # 未知更新时拒绝，因为未检查就下载"清单上次说的东西"正是取回过期 URL 的方式。
        #
        # 任务开始后返回 `{"ok": True, "started": True}`；下载"过程中"的失败经
        # `actionFailed` 到达（对话框过去读取同步返回值，而 120 秒的传输不再阻塞 GUI 线程后
        # 这已不可能）。
        if not self._info.get("ok"):
            return {"ok": False, "reason": "there is no update to download"}
        if self.busy:
            return {"ok": False, "reason": "an update operation is already running"}
        if self._closed:
            return {"ok": False, "reason": "the update service is shutting down"}

        self._path = updater_core.staged_path(self._info.get("latest", ""),
                                              self._info.get("url", ""))
        # Remember WHICH release this download is for, so `install` can refuse to hand a
        # newer check's request an older staged file (check B, forget to download B,
        # press install -> A would be installed as B).
        # 记住这次下载对应"哪个"发布，使 `install` 可以拒绝用旧的暂存文件去满足一次更新的检查
        #（检查到 B、忘记下载 B、按下安装 → 会把 A 当作 B 安装）。
        self._staged_for = {
            "latest": self._info.get("latest", ""),
            "sha256": self._info.get("sha256", ""),
        }
        self._received = 0
        self._total = int(self._info.get("size") or 0)
        self._set_phase("downloading")
        self._start_job(self._run_download)
        return {"ok": True, "started": True}

    def _run_download(self):
        # Pool thread.
        # 线程池线程。
        import time

        last_emit = [0.0]

        def progress(received, total):
            # Throttled to ~10 Hz: the core reports every 64 KiB, which for a large
            # installer is hundreds of queued GUI events per second for a bar that
            # cannot be seen at that resolution.
            # 节流到约 10 Hz：核心每 64 KiB 报告一次，对一个大安装包而言这会产生每秒数百个
            # 排队到 GUI 的事件，而进度条在那个分辨率上根本不可见。
            self._received = int(received)
            if total:
                self._total = int(total)
            now = time.monotonic()
            if now - last_emit[0] >= 0.1:
                last_emit[0] = now
                self.stateChanged.emit()

        try:
            result = updater_core.download(
                self._info.get("url", ""), self._path,
                expected_sha256=self._info.get("sha256", ""),
                expected_md5=self._info.get("md5", ""),
                expected_size=int(self._info.get("size") or 0),
                on_progress=progress)
        except Exception as exc:
            log.exception("update: the download raised")
            result = {"ok": False, "reason": str(exc)}
        self._downloadDone.emit(dict(result))

    @Slot(object)
    def _on_download_done(self, result):
        # GUI thread. Declared as a slot for the same queued-delivery reason as
        # `_on_check_done`.
        # GUI 线程。与 `_on_check_done` 相同，声明为槽以保证排队投递。
        self._received = self._total
        if not result.get("ok"):
            self._set_phase("ready",
                            str(result.get("reason") or "the download failed"))
            self.actionFailed.emit(self._error)
            return
        self._staged_path = result.get("path", "")
        self._set_phase("ready")

    # ---- installing / 安装 -----------------------------------------------

    @Slot(result="QVariantMap")
    def install(self):
        # Hand the verified download to the PLATFORM layer.
        #
        # On Linux this deliberately does NOT replace files: the package manager owns them,
        # and replacing them makes the next upgrade either revert the change or fail. The
        # result says `action: "manual"` so the interface can explain.
        #
        # The orchestration lives here rather than in `core` because `core` may not import
        # the platform layer: `core` downloads and VERIFIES (portable), `platform`
        # performs the platform-specific ACT, and this service decides WHEN.
        # 把已校验的下载交给"平台层"。
        #
        # Linux 上刻意"不"替换文件：包管理器拥有它们，替换会让下次升级要么回退该改动、要么
        # 失败。结果的 `action` 为 "manual"，使界面能作出说明。
        #
        # 编排在此而非在 `core`，因为 `core` 不得导入平台层：`core` 负责下载与"校验"
        #（可移植），`platform` 执行平台相关的"动作"，而本服务决定"何时"。
        path = getattr(self, "_staged_path", "")
        if not path:
            return {"ok": False, "reason": "nothing has been downloaded yet"}
        import os

        if not os.path.isfile(path):
            return {"ok": False, "reason": "the downloaded installer is gone; download it again"}
        staged = getattr(self, "_staged_for", {})
        if (staged.get("latest") != self._info.get("latest", "")
                or staged.get("sha256") != self._info.get("sha256", "")):
            # See `download`: the staged file belongs to a different release than the
            # one the interface is currently offering.
            # 见 `download`：暂存文件属于与界面当前提供的那次发布不同的发布。
            return {"ok": False,
                    "reason": ("the downloaded installer belongs to a different "
                               "release; check again and download it")}
        from gifmanager.platform import installer

        result = installer.install(path)
        self._set_phase("ready", "" if result.get("ok") else str(result.get("reason")))
        self.installFinished.emit(dict(result))
        return result

    @Slot(result=int)
    def purgeStaged(self):
        # Delete staged installers, keeping the one just downloaded.
        # 删除已暂存的安装包，保留刚下载的那个。
        return updater_core.purge_staged(getattr(self, "_staged_path", ""))


__all__ = ["CHECK_CACHE_SECONDS", "STARTUP_CHECK_DELAY_MS", "UpdateService"]
