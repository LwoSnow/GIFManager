"""Backend façade: the single object a front-end talks to.

The pre-refactor `MainWindow` reached directly into `DataManager`, six widgets,
`gif_converter`'s module globals, `QSettings` and three platform-specific
modules, and pushed a refresh to the grid from twenty separate call sites. That
made the window a pull-based god object with no way to observe what changed.

Here a front-end receives one `Backend`, calls methods on it, and subscribes to
`library_changed` / `settings_changed`. The Qt shell adapts those callbacks to
Qt signals; a different front-end adapts them to whatever it has.

重构前的 `MainWindow` 直接伸手进 `DataManager`、六个控件、`gif_converter` 的模块
全局量、`QSettings` 与三个平台专有模块，并从二十个调用点分别推送一次网格刷新。
这使窗口变成一个基于拉取的上帝对象，且无法观察"什么变了"。

在这里，前端拿到一个 `Backend`，在它上面调用方法，并订阅 `library_changed` /
`settings_changed`。Qt 外壳把这些回调适配为 Qt 信号；其他前端适配为它们自己的机制。
"""
import logging
import os
import threading
import time

from gifmanager import APP_NAME, __version__
from gifmanager.backend.settings_store import JsonSettingsStore
from gifmanager.core import fileops, legacy_library
from gifmanager.core import hotkeys as hotkey_core
from gifmanager.core import lang, logging_setup, paths, settings as settings_model
from gifmanager.core.imaging.converter import MediaConverter
from gifmanager.core.store.repository import Store
from gifmanager.platform import current as current_platform
from gifmanager.platform import describe as describe_platform
from gifmanager.platform import process as platform_process

log = logging.getLogger("GIFManager")


def install_platform_paths():
    # Hand the core layer the running system's per-user directory rules.
    #
    # This is the one place the dependency is inverted: `core.paths` must not
    # import `gifmanager.platform`, so the application pushes the resolver in
    # instead. Called before anything resolves a directory.
    # 把当前系统的按用户目录规则交给核心层。
    #
    # 这是唯一一处依赖反转：`core.paths` 不得导入 `gifmanager.platform`，因此由应用
    # 把解析器推进去。必须在任何目录解析之前调用。
    from gifmanager import platform as platform_layer

    paths.install_path_resolver(platform_layer.path_function)

# Notification kinds delivered to subscribers. A front-end maps these onto its
# own refresh logic; the backend never knows what a widget is.
# 投递给订阅者的通知类型。前端把它们映射到自己的刷新逻辑；后端从不关心什么是控件。
CHANGE_LIBRARY = "library"      # groups or emoji rows changed / 分组或表情行发生变化
CHANGE_SETTINGS = "settings"    # settings changed / 设置发生变化
CHANGE_LANGUAGE = "language"    # the active language changed / 当前语言发生变化


# Marker left behind by a cancelled first-run migration. Its presence tells the
# next start that an empty database may have been created by opening the store.
# 被取消的首次迁移留下的标记。它的存在告诉下次启动：打开存储可能创建了一个空数据库。
ADOPTION_MARKER = ".adoption-incomplete"

# Records a permanent "do not ask" per legacy folder the user declined to merge.
# 记录用户拒绝合并的每个旧目录，表示"不要再问"。
LEGACY_MERGE_MARKER = ".legacy-merge-dismissed"


class Backend:
    # Application services, wired once and shared by the whole process.
    #
    # Construction is deliberately side-effect free apart from opening the data
    # store: nothing touches a window, a tray icon or a global hotkey, so a
    # headless test can build a backend and exercise every service.
    # 应用服务，装配一次并全进程共享。
    #
    # 除了打开数据存储，构造刻意没有副作用：不碰窗口、托盘图标或全局热键，因此
    # 无界面测试可以构建后端并演练每一个服务。
    def __init__(self, data_dir=None, settings_store=None, converter=None,
                 language_manager=None, adoption_progress=None,
                 adoption_cancel=None):
        # The platform's directory rules and subprocess policy are installed
        # before anything reads a path or spawns a process.
        # 在读取任何路径或启动任何子进程之前，先安装平台的目录规则与子进程策略。
        install_platform_paths()

        self.data_dir = data_dir or paths.data_dir()
        # Remembered for the legacy-merge prompt, which follows the SAME rule as the adoption
        # above: an
        # explicit `data_dir` means a test or a portable run, and asking such a caller to merge
        # a library
        # found on the developer's machine would open a modal dialog over the thing being tested.
        # 供旧库合并提示使用，规则与上面的"接收"一致：显式传入 `data_dir` 意味着测试或便携运行，向这类
        # 调用方询问是否合并"开发者机器上"找到的素材库，会在被测界面之上弹出一个模态对话框。
        self._data_dir_was_explicit = data_dir is not None

        # Adopt a 1.0.6 library the FIRST time this release runs.
        #
        # 1.0.6 kept its database in `<program>/data` (portable) or
        # `Documents/GIFManager` (installed); this release uses the per-user data
        # directory. Without this step an upgrading user starts to an empty library
        # while their stickers sit untouched in the old folder - the single biggest
        # upgrade hazard this rewrite had. The COPY leaves the original in place, so a
        # failed adoption costs nothing and a user who dislikes the result can go back.
        #
        # Skipped when the caller passed an explicit `data_dir` (tests and portable
        # runs), because adopting a real library into a temporary directory would be
        # both surprising and slow.
        # 在本次发布"第一次"运行时接收 1.0.6 的素材库。
        #
        # 1.0.6 把数据库放在 `<程序>/data`（便携）或 `Documents/GIFManager`（安装版）；
        # 本发布使用按用户的数据目录。没有这一步，升级的用户会面对一个空素材库，而贴纸
        # 原封不动躺在旧目录里——这是本次重写最大的升级隐患。复制会保留原目录，因此接收
        # 失败没有代价，用户若不满意也能退回。
        #
        # 调用方显式传入 `data_dir` 时跳过（测试与便携运行）：把真实素材库接收进临时目录
        # 既令人意外又慢。
        self.legacy_library_source = ""
        self.legacy_library_cancelled = False
        if data_dir is None:
            self.legacy_library_source = self._adopt_legacy_library(
                progress=adoption_progress, cancel=adoption_cancel)

        self.settings_store = settings_store or JsonSettingsStore(
            path=_settings_path(self.data_dir))
        self.settings = settings_model.from_mapping(self.settings_store.read_all())

        # Hand the stored thread count to the native library BEFORE anything decodes.
        #
        # The Rust pipeline sizes its worker pool with rayon, which reads `RAYON_NUM_THREADS` when
        # the global pool is initialised - and there is no exported setter, so an environment
        # variable is the only channel. Setting it here works because the backend is built before
        # the first image is decoded; a CHANGE therefore needs a restart, which is why the
        # `thread_count` row is flagged `restart=True` in the settings schema.
        #
        # Measured before this: the setting was stored and read by nobody, and the library always
        # reported all cores (16 on this machine) whatever the user chose.
        # 在任何解码发生"之前"把存储的线程数交给原生库。
        #
        # Rust 管线用 rayon 决定工作线程池大小，而它在全局池初始化时读取 `RAYON_NUM_THREADS`——并
        # 没有导出的 setter，因此环境变量是唯一通道。放在此处可行，是因为后端在第一次解码之前就被构建；
        # 因此"修改"需要重启，这也是设置 schema 里 `thread_count` 行被标记为 `restart=True` 的原因。
        #
        # 在此之前的实测：该设置被存储、却没有任何东西读它，库总是报告全部核心（本机 16），无论用户
        # 选择什么。
        thread_count = int(self.settings.thread_count or 0)
        if thread_count > 0:
            os.environ["RAYON_NUM_THREADS"] = str(thread_count)

        # `platform_process` implements the interface `MediaConverter` expects
        # (console suppression on Windows, encoding-tolerant output decoding);
        # injecting it keeps the converter's own default OS-free.
        # `platform_process` 实现了 `MediaConverter` 期望的接口（Windows 上抑制控制台、
        # 容忍编码的输出解码）；注入它使转换器自身的默认实现与系统无关。
        self.converter = converter or MediaConverter(
            ffmpeg_path=self.settings.ffmpeg_path,
            ffmpeg_enabled=self.settings.ffmpeg_enabled,
            process_runner=platform_process)
        self.store = Store(data_dir=self.data_dir, converter=self.converter)

        # One language manager for the process. The core module keeps a default
        # singleton for call sites that cannot take an injected one; the backend
        # installs the configured language onto it so both agree.
        # 全进程一个语言管理器。核心模块为无法注入的调用点保留默认单例；后端把配置的
        # 语言装载到它上面，使两者一致。
        self.language = language_manager or lang.LanguageManager()
        self.language.set_language(self.settings.language)
        lang.set_manager(self.language)

        self.platform = current_platform()
        self._platform_report = None

        # Re-assert the autostart entry on every start when it is enabled.
        #
        # It used to be written only when the setting CHANGED, so an entry that was
        # removed by a cleanup tool - or left pointing at an old executable after the
        # application was moved - stayed broken while the switch still said "on".
        # 启用时每次启动都重新确认自启项。
        #
        # 它过去只在设置"变化"时写入，于是被清理工具删掉的自启项——或在程序被移动后仍指向
        # 旧可执行文件的项——会一直坏着，而开关还显示"开"。
        if self.settings.autostart:
            try:
                self.apply_autostart()
            except Exception:
                log.exception("backend: re-asserting autostart failed")

        # Re-assert the GPU preference only when acceleration is ON; see the method
        # for why startup must never clear a preference.
        # 仅在加速开启时重新确认 GPU 偏好；启动为何绝不清除偏好见该方法。
        if self.settings.gpu_accel:
            try:
                self.apply_gpu_preference()
            except Exception:
                log.exception("backend: re-asserting the GPU preference failed")

        self._subscribers = []
        self._lock = threading.RLock()
        self._closed = False
        # GPU information cache. `None` means "the registry has not been read yet";
        # the adapter list is a microsecond read, but it must not run on every
        # settings-model row access.
        # GPU 信息缓存。`None` 表示"注册表尚未读取"；适配器列表是微秒级读取，但不能在每次
        # 设置模型取行时都跑。
        self._gpu_installed = None
        self._gpu_process = []
        # True once the (slow) per-process probe has actually run, so the settings
        # page can say "not probed yet" instead of claiming "no GPU usage".
        # 为 True 表示（较慢的）按进程探测确实跑过，使设置页能说"尚未探测"，而不是声称
        # "没有 GPU 使用"。
        self._gpu_probed = False

        log.info("backend ready: data=%s platform=%s version=%s",
                 self.data_dir, self.platform.key, __version__)

    def _legacy_library_candidates(self):
        # Where 1.0.6 kept its library, most likely first.
        #
        # Portable 1.0.6: `<exe>/data`. An installed 1.0.6: `Documents/GIFManager`
        # (the fallback its `_app_data_dir` used when the install directory was not
        # writable). Running from source, the previous checkout sat next to this one,
        # which is why the sibling `GIFManager/data` is listed too.
        # 1.0.6 把素材库放在哪里，最可能的在前。
        #
        # 便携版 1.0.6：`<exe>/data`。安装版 1.0.6：`Documents/GIFManager`（其
        # `_app_data_dir` 在安装目录不可写时使用的回退）。从源码运行时，上一个检出目录
        # 就在本目录旁边，因此也列出同级的 `GIFManager/data`。
        # Where a 1.x install actually kept its library.
        #
        # `Documents/GIFManager` is the real location: that is where the installed 1.x build
        # wrote when its
        # program folder was not writable, which is the case for every normal installation. A
        # portable 1.x
        # build used `<exe>/data`, so that is checked too - but only when THIS build is frozen,
        # because in a
        # source checkout `<exe>/data` would be the developer's own folder.
        #
        # The previous version also probed `<repo>/../GIFManager/data` and `<repo>/data`, i.e.
        # the old
        # project's checkout. That is a TEST library, not a user's storage: on this very
        # machine it held 626
        # stickers from development runs, and it sorted BEFORE Documents - so the merge prompt
        # offered the
        # test data to a user whose real library was elsewhere.
        # 1.x 安装版真正存放素材库的位置。
        #
        # `Documents/GIFManager` 才是真实位置：安装在程序目录不可写时（对每一次正常安装都成立）1.x 就写在
        # 那里。便携版 1.x 使用 `<exe>/data`，因此也检查它——但只在"本构建已冻结"时，因为源码检出里的
        # `<exe>/data` 是开发者自己的目录。
        #
        # 上一版还探测 `<repo>/../GIFManager/data` 与 `<repo>/data`，也就是旧项目的检出目录。那是"测试"
        # 素材库，不是用户的存储：就在这台机器上，它装着开发期间产生的 626 张贴纸，而且排在 Documents
        # "之前"——于是合并提示会把测试数据推荐给真实素材库在别处的用户。
        candidates = []
        if paths.is_frozen():
            candidates.append(os.path.join(paths.executable_dir(), "data"))
        try:
            from gifmanager import platform as platform_layer

            # `path_function(...)`, not `platform.user_documents_dir()`: the platform package
            # exposes the
            # per-user directories THROUGH the running backend's override table, and there is no
            # module-level
            # `user_documents_dir`. The direct call raised
            #     AttributeError: module 'gifmanager.platform' has no attribute 'user_documents_dir'
            # which the surrounding `except` logged with a full traceback - so the Documents
            # fallback never
            # ran (a 1.0.6 install kept in Documents was never found) and every startup printed
            # a traceback
            # that looked like a crash.
            # 用 `path_function(...)` 而不是 `platform.user_documents_dir()`：平台包是通过运行中后端的覆盖表
            # 暴露这些按用户目录的，并不存在模块级的 `user_documents_dir`。直接调用会抛
            #     AttributeError: module 'gifmanager.platform' has no attribute 'user_documents_dir'
            # 而外层的 `except` 会把完整堆栈记进日志——于是 Documents 回退从未生效（放在 Documents 里的
            # 1.0.6 安装永远找不到），且每次启动都打印一段看起来像崩溃的堆栈。
            documents = platform_layer.path_function("user_documents_dir")()
            if documents:
                candidates.append(os.path.join(documents, "GIFManager"))
        except Exception:
            log.exception("backend: cannot resolve the documents directory")

        # The previous checkout of this project, which is where a library written by a 1.x run
        # from source actually lives.
        #
        # This entry was REMOVED once, on the reasoning that `<repo>/../GIFManager/data` is only
        # test data. That was wrong for the machine that reported an empty library: the 626
        # stickers were exactly there, nothing had been deleted, and with the entry gone there was
        # no path left by which the application could see them. It is listed LAST, so an installed
        # 1.x library in Documents still wins, and a merge is only ever OFFERED (the user confirms)
        # or performed into an empty data directory - never in place, never destructive.
        # 本项目的上一个检出目录，也就是"从源码运行的 1.x"真正写出素材库的地方。
        #
        # 这一项曾被"移除"，理由是 `<repo>/../GIFManager/data` 只是测试数据。对报告空素材库的那台机器
        # 而言这是错的：626 张贴纸恰好就在那里，数据没有被删，而这一项消失后应用再没有任何路径能看见它们。
        # 现在它排在"最后"，因此 Documents 里的 1.x 安装库优先；而且合并只会被"询问"（由用户确认）或在
        # 数据目录为空时执行——绝不原地修改，绝不破坏。
        try:
            # `paths.executable_dir()` is the PACKAGE directory when running from source
            # (`<repo>/gifmanager`), so the repository root is its parent and the sibling
            # checkout is
            # one level above that. A frozen build has no "previous checkout" to look at.
            # 从源码运行时 `paths.executable_dir()` 是"包"目录（`<repo>/gifmanager`），因此仓库根是它的
            # 父目录，而同级的上一个检出在再往上一层。冻结后的构建没有"上一个检出"可看。
            if not paths.is_frozen():
                repository = os.path.dirname(paths.executable_dir())
                candidates.append(os.path.join(os.path.dirname(repository),
                                               "GIFManager", "data"))
        except Exception:
            log.exception("backend: cannot resolve the previous checkout")

        found = []
        seen = set()
        for candidate in candidates:
            try:
                absolute = os.path.abspath(candidate)
            except OSError:
                continue
            if absolute in seen:
                continue
            seen.add(absolute)
            if os.path.isfile(os.path.join(absolute, "emoji.db")):
                found.append(absolute)
        return found

    def _library_is_empty(self, database):
        # True when the library has no emoji rows. Read-only and defensive: a corrupt
        # or missing database counts as NOT empty, so adoption never deletes something
        # it does not understand.
        # 素材库没有表情行时为 True。只读且防御性：损坏或缺失的数据库视为「非空」，使接收
        # 绝不会删除它不理解的东西。
        import sqlite3

        try:
            connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        except sqlite3.Error:
            return False
        try:
            row = connection.execute("SELECT COUNT(*) FROM emojis").fetchone()
            return bool(row) and int(row[0]) == 0
        except sqlite3.Error:
            return False
        finally:
            connection.close()

    def _adopt_legacy_library(self, progress=None, cancel=None):
        # Bring a legacy library into this release's (empty) data directory.
        # Returns the source path when it adopted one, else "".
        #
        # The database file is the marker: `emojis/` alone could be a half-deleted
        # folder, and adopting that would show rows pointing at nothing.
        #
        # # Why this is not a plain tree copy
        #
        # A library can hold gigabytes of stickers, and this runs BEFORE the window
        # appears. Copying every byte would make the first launch look hung for
        # minutes. `fileops.adopt_tree` hard-links the images instead: the bytes stay
        # in one place, the old folder keeps working, and the cost is one directory
        # entry per file. The SQLite files are copied (this application writes them
        # in place), which is what keeps the OLD database untouched.
        # 把旧素材库纳入本次发布（尚为空）的数据目录。接收成功时返回来源路径，否则返回 ""。
        #
        # 判据是数据库文件：只有 `emojis/` 可能是个删了一半的目录，接收它会产生指向空
        # 无的记录。
        #
        # # 为什么不是普通整树复制
        #
        # 素材库可能有数 GB，而这段逻辑运行在窗口出现"之前"。逐字节复制会让首次启动看起来
        # 卡住好几分钟。`fileops.adopt_tree` 改为对图片做硬链接：字节只存一处，旧目录仍
        # 可用，代价是每个文件一个目录项。SQLite 文件会复制（本应用会原地写它们），这正是
        # 让"旧"数据库保持原样的原因。
        current_db = os.path.join(self.data_dir, "emoji.db")
        marker = os.path.join(self.data_dir, ADOPTION_MARKER)
        if os.path.isfile(marker) and os.path.isfile(current_db):
            # A previous run was cancelled (or crashed) and its empty database was
            # created by opening the store. Delete that empty database so the
            # migration can run again; if the user added stickers meanwhile, keep
            # their library and drop the marker instead.
            # 上一次运行被取消（或崩溃），而它打开存储时创建了空数据库。删掉这个空库让迁移
            # 重新运行；若用户其间添加了贴纸，则保留其素材库并删除标记。
            if self._library_is_empty(current_db):
                for suffix in ("", "-wal", "-shm"):
                    fileops.remove_quietly(current_db + suffix)
            else:
                fileops.remove_quietly(marker)
        if os.path.isfile(current_db):
            return ""
        for source in self._legacy_library_candidates():
            if os.path.abspath(source) == os.path.abspath(self.data_dir):
                continue
            started = time.monotonic()
            # The marker lets the NEXT start recognise a cancelled migration whose
            # empty database was created by opening the store.
            # 标记让下次启动识别出「被取消、且因打开存储而产生了空库」的迁移。
            try:
                with open(marker, "w", encoding="utf-8") as handle:
                    handle.write(source + "\n")
            except OSError:
                log.exception("backend: cannot write the adoption marker")
            try:
                counts = fileops.adopt_tree(source, self.data_dir,
                                            progress=progress, cancel=cancel)
            except OSError:
                log.exception("backend: cannot adopt the legacy library %s", source)
                continue
            elapsed = time.monotonic() - started
            if counts.get("cancelled"):
                self.legacy_library_cancelled = True
                log.info("backend: the 1.0.6 adoption was cancelled; "
                         "it will be retried on the next start")
                return ""
            if os.path.isfile(current_db):
                fileops.remove_quietly(marker)
                log.info("backend: adopted the 1.0.6 library at %s "
                         "(%s files: %s linked, %s copied, %s failed) in %.2fs",
                         source, counts["files"], counts["linked"],
                         counts["copied"], counts["failed"], elapsed)
                return source
            log.warning("backend: adopted %s but no emoji.db arrived "
                        "(%s files, %s failed, %.2fs)", source,
                        counts["files"], counts["failed"], elapsed)
        return ""

    # ---- an ALREADY USED library meeting an older one / 已有库遇到旧库 -----
    #
    # `_adopt_legacy_library` above only runs when this release has no library yet: it is the
    # upgrade path,
    # and it is silent because there is nothing to overwrite. The situation below is the other
    # half - the
    # user already has stickers HERE and an older library exists elsewhere - and that one needs
    # consent,
    # because merging 600 stickers into a curated library is not a default.
    # 上面的 `_adopt_legacy_library` 只在本次发布尚无素材库时运行：那是升级路径，之所以静默是因为没有
    # 可覆盖的东西。下面的情形是另一半——用户"已经"在这里有贴纸，而别处还存在一个旧库——这一半需要征得
    # 同意，因为把 600 张贴纸合并进一个被精心整理的库不是默认行为。

    def _legacy_merge_marker(self):
        # The file that records a permanent "no" per legacy folder.
        # 记录对每个旧目录"永久不"的文件。
        return os.path.join(self.data_dir, LEGACY_MERGE_MARKER)

    def _dismissed_legacy_paths(self):
        # Paths the user has already refused. A file, not a setting: it is a decision about
        # THIS machine's
        # folders, and the settings schema is synchronised into the library and shown in the UI.
        # 用户已拒绝的路径。用文件而非设置项：这是关于"本机目录"的决定，而设置 schema 会被同步进素材库并
        # 显示在界面上。
        dismissed = set()
        try:
            with open(self._legacy_merge_marker(), "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if line:
                        dismissed.add(os.path.normcase(os.path.abspath(line)))
        except OSError:
            pass
        return dismissed

    def is_library_empty(self):
        # True when the CURRENT library has no stickers. Public because the front-end uses it
        # to tell the
        # two upgrade situations apart.
        # 当前素材库没有贴纸时为 True。公开它是因为前端用它区分两种升级情形。
        return bool(self._library_is_empty(os.path.join(self.data_dir, "emoji.db")))

    def pending_legacy_merge(self):
        # Describe a legacy library the user may want to merge, or {} when there is nothing to
        # ask about.
        #
        # Asked only when this library ALREADY has stickers: the empty case is handled by the
        # automatic
        # adoption, and asking about it would be a question with an obviously correct answer.
        # 描述一个用户可能想合并的旧素材库；无事可问时返回 {}。
        #
        # 仅当本库"已有"贴纸时才有此问：空库情形由自动接收处理，对它提问等于问一个答案显然的问题。
        if self._data_dir_was_explicit:
            # See `_data_dir_was_explicit`: tests and portable runs supply their own folder and
            # must not be
            # interrupted by a question about this machine's libraries.
            # 见 `_data_dir_was_explicit`：测试与便携运行自带目录，不应被"本机素材库"的问题打断。
            return {}
        # # Why an EMPTY library is asked too
        #
        # Automatic adoption runs only while this data directory has no `emoji.db`. The empty
        # database is created the moment the window opens, so a first launch that found nothing left
        # behind exactly the state in which adoption never runs again - and, with this condition in
        # place, in which the user was never asked either: an empty grid, no question, and a real
        # library sitting one folder away. An empty library is therefore asked as well.
        # # 为什么"空素材库"也要询问
        #
        # 自动接收只在本数据目录"没有" `emoji.db` 时运行。而空数据库在窗口打开的那一刻就会被创建，因此一次
        # "什么都没找到"的启动恰好留下了"接收永不再运行"的状态——若再叠加这个条件，用户连询问都得不到：
        # 空白网格、没有提问，而真实素材库就在隔壁目录。因此空素材库同样询问。
        dismissed = self._dismissed_legacy_paths()
        current = os.path.normcase(os.path.abspath(self.data_dir))
        for source in self._legacy_library_candidates():
            absolute = os.path.abspath(source)
            if os.path.normcase(absolute) == current:
                continue
            if os.path.normcase(absolute) in dismissed:
                continue
            described = legacy_library.describe(absolute)
            if described and (described["stickers"] or described["groups"]):
                return described
        return {}

    def merge_legacy_library(self, directory, progress=None):
        # Merge one legacy library into this one and report what happened.
        #
        # `progress(done, total)` is forwarded to the row-level merge, so a large
        # merge can keep the window painting instead of reporting "not responding".
        # 把一个旧素材库合并进本库，并报告结果。
        #
        # `progress(done, total)` 转发给行级的合并过程，使大合并能让窗口继续绘制，而不是报告
        # "未响应"。
        summary = legacy_library.merge_into(self.store, directory, progress=progress)
        log.info("backend: merged the legacy library at %s "
                 "(groups %s, images %s, texts %s, duplicates %s, missing %s, failed %s)",
                 directory, summary["groups"], summary["stickers"], summary["texts"],
                 summary["duplicates"], summary["missing"], summary["failed"])
        if summary["stickers"] or summary["texts"] or summary["groups"]:
            self.notify("library", {"action": "merge", "summary": summary})
        # Recorded either way. A merge that brought something is DONE - asking again would
        # offer to merge a
        # library the user already merged. A merge that brought nothing (every file missing,
        # every row a
        # duplicate) is also answered: there is nothing left to contribute, and re-asking every
        # start is
        # noise. The marker means "this folder has been dealt with", which is what both cases are.
        # 两种情况都记录。带来东西的合并已经"完成"——再问等于提议合并用户已经合并过的库。什么都没带来的合并
        # （文件全缺、每行都是重复）同样已有答案：那里再无东西可贡献，每次启动重问只是噪音。标记的含义是
        # "这个目录已经处理过"，而两种情形都符合。
        self.dismiss_legacy_merge(directory)
        return summary

    def dismiss_legacy_merge(self, directory):
        # Record a permanent refusal for `directory`.
        # 记录对 `directory` 的永久拒绝。
        try:
            with open(self._legacy_merge_marker(), "a", encoding="utf-8") as handle:
                handle.write(os.path.abspath(str(directory)) + "\n")
        except OSError:
            log.exception("backend: cannot record the refused legacy library")

    # ---- notifications / 通知 -------------------------------------------

    def subscribe(self, callback):
        # Register `callback(kind, payload)` and return an unsubscribe callable.
        #
        # Callbacks run on the thread that performed the mutation, so a
        # front-end must marshal to its UI thread. This replaces the twenty
        # direct `_refresh_emoji_grid()` calls scattered through the old window.
        # 注册 `callback(kind, payload)` 并返回取消订阅的可调用对象。
        #
        # 回调在"执行变更的那个线程"上运行，因此前端必须转投到自己的界面线程。这取代
        # 了旧窗口里散落的二十处直接 `_refresh_emoji_grid()` 调用。
        with self._lock:
            self._subscribers.append(callback)

        def unsubscribe():
            with self._lock:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)

        return unsubscribe

    def notify(self, kind, payload=None):
        with self._lock:
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback(kind, payload)
            except Exception:
                log.exception("backend subscriber failed for %s", kind)

    # ---- settings / 设置 -------------------------------------------------

    def load_settings(self):
        # Re-read the store and return the normalised settings /
        # 重新读取存储并返回规范化后的设置
        self.settings = settings_model.from_mapping(
            self.settings_store.read_all())
        return self.settings

    def apply_settings(self, new_settings, persist=True):
        # Adopt `new_settings`, persist it, and push it into the services that
        # depend on it. Returns the fields that actually changed, so a front-end
        # can skip re-applying everything.
        # 采用 `new_settings`、持久化它，并推送到依赖它的服务。返回真正变化的字段，
        # 使前端可以跳过重应用全部设置。
        previous = self.settings
        changed = settings_model.diff(previous, new_settings)
        self.settings = new_settings

        if "ffmpeg_enabled" in changed or "ffmpeg_path" in changed:
            self.apply_converter_settings()
        if "language" in changed:
            self.language.set_language(new_settings.language)
        # Autostart is a PLATFORM action, not a stored preference.
        #
        # The switch used to write `autostart: true` into the settings file and change nothing on
        # disk, so the user was told the application would start with the session and it never did.
        # Measured on Arch + niri: after enabling it, `platform.autostart().is_enabled(...)` still
        # answered False and no `~/.config/autostart/gifmanager.desktop` existed.
        #
        # 自启是一个"平台动作"而不是一个存储的偏好。
        #
        # 这个开关过去只是把 `autostart: true` 写进设置文件、磁盘上什么都没变，于是用户被告知应用
        # 会随会话启动，而它从未如此。在 Arch + niri 上实测：启用之后
        # `platform.autostart().is_enabled(...)` 仍回答 False，且不存在
        # `~/.config/autostart/gifmanager.desktop`。
        if "autostart" in changed:
            self.apply_autostart()
        if "gpu_accel" in changed or "gpu_pref" in changed:
            # The GPU request is a PLATFORM action, not a stored preference: the
            # switch used to change nothing outside the JSON file. `explicit=True`
            # so turning it OFF really clears the Windows entry.
            # GPU 请求是"平台动作"而不是存储的偏好：该开关过去只改 JSON 文件里的值。
            # `explicit=True` 使"关闭"真的清除 Windows 上的条目。
            self.apply_gpu_preference(explicit=True)

        if persist:
            self.settings_store.write_many(
                settings_model.to_mapping(new_settings))
        self.notify(CHANGE_SETTINGS, changed)
        return changed

    def apply_gpu_preference(self, explicit=False):
        # Ask the OS to run this program on the chosen GPU, or clear that request.
        #
        # `explicit` distinguishes "the user just changed the GPU settings" from
        # "the application started". Startup only ever WRITES a preference it was
        # asked for; it never clears one, because a user may have set the same
        # per-application entry themselves in Windows Settings, and rewriting that
        # on every launch would silently discard their choice. Clearing happens only
        # when the switch is turned off in our own settings.
        # 请求操作系统让本程序使用所选显卡，或清除该请求。
        #
        # `explicit` 区分"用户刚改了 GPU 设置"与"程序启动了"。启动时只会"写入"被要求的
        # 偏好，绝不清除，因为用户可能自己在 Windows 设置里为同一应用设过该项，每次启动都
        # 重写会静默丢弃他们的选择。只有在自己的设置里关闭开关时才清除。
        from gifmanager import platform as platform_layer

        try:
            service = platform_layer.gpu_preference()
        except Exception:
            log.exception("gpu: cannot resolve the preference service")
            return False
        if not getattr(service, "available", False):
            return False
        try:
            executable = service.current_executable()
        except Exception:
            log.exception("gpu: cannot resolve the process image")
            return False
        if not executable:
            return False
        if self.settings.gpu_accel:
            preference = int(self.settings.gpu_pref or 0)
        elif explicit:
            preference = 0
        else:
            return False
        try:
            ok = bool(service.apply(executable, preference))
        except Exception:
            log.exception("gpu: applying the preference failed")
            return False
        log.info("gpu: preference %s for %s (%s)", preference, executable,
                 "ok" if ok else "failed")
        return ok

    def gpu_adapters(self, include_process=False):
        # Installed display adapters, plus (optionally) which ones THIS process has
        # used. Returns {"installed": [...], "process": [...]}.
        #
        # The installed list is a registry read measured in microseconds and is cached
        # after the first call. The process list is a PowerShell GPU performance
        # counter query that can take SECONDS, so it only runs when the caller asks
        # for it - and the front-end asks from a worker thread, never from a paint or
        # a settings-row read.
        # 已安装的显示适配器，外加（可选）本进程实际用过的那些。返回
        # {"installed": [...], "process": [...]}。
        #
        # 已安装列表是微秒级的注册表读取，首次调用后缓存。进程列表是 PowerShell 的 GPU
        # 性能计数器查询，可能要"数秒"，因此只在调用方要求时运行——而前端从工作线程请求它，
        # 绝不在绘制或读取设置行时运行。
        from gifmanager import platform as platform_layer

        if include_process:
            try:
                service = platform_layer.gpu_preference()
            except Exception:
                log.exception("gpu: cannot resolve the preference service")
                service = None
            if service is not None and getattr(service, "available", False):
                try:
                    self._gpu_installed = list(service.list_adapters())
                except Exception:
                    log.exception("gpu: adapter enumeration failed")
                try:
                    self._gpu_process = list(service.process_adapters())
                except Exception:
                    log.exception("gpu: process adapter probe failed")
                    self._gpu_process = []
            self._gpu_probed = True
            return {"installed": list(self._gpu_installed or []),
                    "process": list(self._gpu_process)}
        if self._gpu_installed is None:
            self._gpu_installed = []
            try:
                service = platform_layer.gpu_preference()
            except Exception:
                log.exception("gpu: cannot resolve the preference service")
                service = None
            if service is not None and getattr(service, "available", False):
                try:
                    self._gpu_installed = list(service.list_adapters())
                except Exception:
                    log.exception("gpu: adapter enumeration failed")
        return {"installed": list(self._gpu_installed),
                "process": list(self._gpu_process)}

    def gpu_probed(self):
        # Whether the slow per-process probe has run at least once.
        # 较慢的按进程探测是否至少跑过一次。
        return bool(self._gpu_probed)

    def gpu_preference_target(self):
        # The executable Windows keys the preference on, and the stored value.
        # Returns {"executable": str, "stored": int | None}.
        # Windows 用作首选项键的可执行文件，以及已存储的值。返回
        # {"executable": str, "stored": int | None}。
        from gifmanager import platform as platform_layer

        try:
            service = platform_layer.gpu_preference()
        except Exception:
            log.exception("gpu: cannot resolve the preference service")
            return {"executable": "", "stored": None}
        if not getattr(service, "available", False):
            return {"executable": "", "stored": None}
        try:
            executable = str(service.current_executable() or "")
        except Exception:
            log.exception("gpu: cannot resolve the process image")
            executable = ""
        stored = None
        if executable:
            try:
                stored = service.get(executable)
            except Exception:
                log.exception("gpu: cannot read the stored preference")
        return {"executable": executable, "stored": stored}

    def apply_autostart(self):
        # Create or remove the platform's autostart entry. Returns True when the platform agrees
        # with the stored value afterwards.
        #
        # `platform.autostart()` is a MODULE-level accessor, not an attribute of the `Platform`
        # object - reaching for `current_platform().autostart` raises AttributeError, which is how
        # the first version of this method would have failed on every settings change.
        # 创建或移除平台的自启条目。平台随后与存储值一致时返回 True。
        #
        # `platform.autostart()` 是"模块级"访问器，不是 `Platform` 对象的属性——去取
        # `current_platform().autostart` 会抛 AttributeError，而这正是本方法的第一个版本会在每次
        # 设置变更时失败的方式。
        from gifmanager import APP_ID
        from gifmanager import platform as platform_layer

        service = platform_layer.autostart()
        if not service.available:
            log.info("autostart: the backend is unavailable on this platform")
            return False
        wanted = bool(self.settings.autostart)
        command = self.autostart_command()
        try:
            service.set_enabled(APP_ID, command, wanted)
        except Exception:
            log.exception("autostart: set_enabled(%r) failed", wanted)
            return False
        actual = bool(service.is_enabled(APP_ID))
        if actual != wanted:
            log.warning("autostart: asked for %r but the backend reports %r", wanted, actual)
            return False
        log.info("autostart: %s", "enabled" if wanted else "disabled")
        return True

    @staticmethod
    def autostart_command():
        # The command an autostart entry should run.
        #
        # Built from the RUNNING interpreter rather than from a resolved `gifmanager` script: on a
        # source checkout that script lives in the project's own venv, which is usually not on
        # `PATH` (measured on Arch: `.venv/bin` is not), so a bare `gifmanager` in the entry would
        # fail at login with "command not found" and no visible error.
        #
        # Quoting is delegated to the platform backend's `command_for`. It used to be
        # `shlex.quote(...)`, which is a POSIX-shell rule: on Windows a path containing a space
        # became `'C:\Program Files\GIFManager\GIFManager.exe'` - single quotes that
        # `CreateProcess` does not understand, so the Run-key entry was unable to start the
        # application at all while `is_enabled()` still reported success. Each platform backend
        # already owns the correct quoting (`WindowsAutostart.command_for` uses double quotes),
        # so there is no reason to reinvent it here.
        # 自启条目应当运行的命令。
        #
        # 用"正在运行的解释器"构造，而不是解析出的 `gifmanager` 脚本：在源码检出里该脚本位于项目
        # 自己的 venv 中，而它通常不在 `PATH` 上（Arch 上实测 `.venv/bin` 不在），因此条目里写一个
        # 裸 `gifmanager` 会在登录时以"找不到命令"失败，且没有任何可见错误。
        #
        # 引号规则委托给平台后端的 `command_for`。这里过去用 `shlex.quote(...)`，那是 POSIX shell
        # 的规则：在 Windows 上含空格的路径会变成 `'C:\Program Files\GIFManager\GIFManager.exe'`
        # ——`CreateProcess` 不认识的单引号，于是 Run 键条目根本无法启动程序，而
        # `is_enabled()` 仍报告成功。各平台后端本就负责正确的引号规则
        # （`WindowsAutostart.command_for` 用双引号），因此没有理由在此重新发明。
        import sys

        from gifmanager import platform as platform_layer

        service = platform_layer.autostart()
        command_for = getattr(service, "command_for", None)
        if callable(command_for):
            return command_for(sys.executable, ("-m", "gifmanager"))
        # No quoting helper (an unsupported platform): be conservative per OS.
        # 没有引号辅助函数（不受支持的平台）：按操作系统保守处理。
        if os.name == "nt":
            return f'"{sys.executable}" -m gifmanager'
        import shlex

        return f"{shlex.quote(sys.executable)} -m gifmanager"

    def apply_converter_settings(self):
        self.converter.configure(
            path=self.settings.ffmpeg_path,
            enabled=self.settings.ffmpeg_enabled)

    def save_session(self, window_geometry=None, last_group_name=None):
        # Persist session state that only a front-end knows about /
        # 持久化只有前端才知道的会话状态
        payload = {}
        if window_geometry is not None:
            payload["window_geometry"] = window_geometry
            self.settings.window_geometry = window_geometry
        if last_group_name is not None:
            payload["last_group_name"] = last_group_name
            self.settings.last_group_name = last_group_name
        if payload:
            self.settings_store.write_many(payload)
        self.settings_store.sync()
        return payload

    # ---- language / 语言 -------------------------------------------------

    def set_language(self, code):
        self.language.set_language(code)
        self.settings.language = code
        self.settings_store.write_many({"language": code})
        self.notify(CHANGE_LANGUAGE, code)
        return code

    def tr(self, key, **kwargs):
        return self.language.t(key, **kwargs)

    def available_languages(self):
        return self.language.available_languages()

    # ---- platform capabilities / 平台能力 --------------------------------

    def platform_report(self, refresh=False):
        # Cached capability report. Mirrors the platform layer's own table and
        # adds the setting-level capability names, so a settings page can ask
        # "can this system do X" with one call.
        # 带缓存的能力报告。镜像平台层自身的表，并加入设置层的能力名，使设置页一次调用
        # 就能问"本系统能不能做 X"。
        if self._platform_report is None or refresh:
            report = describe_platform()
            provided = {
                row["service"]: bool(row["available"])
                for row in report["services"]
            }
            report["capabilities"] = {
                settings_model.CAPABILITY_GPU_PREFERENCE:
                    provided.get("gpu_preference", False),
                settings_model.CAPABILITY_GLOBAL_HOTKEY:
                    provided.get("hotkeys", False),
                settings_model.CAPABILITY_GLOBAL_SCROLL:
                    provided.get("scroll", False),
                settings_model.CAPABILITY_AUTOSTART:
                    provided.get("autostart", False),
                settings_model.CAPABILITY_AUTO_INPUT:
                    provided.get("input", False),
                # The OpenGL viewport only makes sense where an adapter
                # preference can be expressed at all.
                # 只有在能够表达适配器首选项的地方，OpenGL 视口才有意义。
                settings_model.CAPABILITY_GPU_VIEWPORT:
                    provided.get("gpu_preference", False),
            }
            self._platform_report = report
        return self._platform_report

    def supports(self, capability):
        if not capability:
            return True
        return bool(self.platform_report()["capabilities"].get(capability, False))

    # ---- library convenience / 库便捷方法 --------------------------------

    def groups(self):
        return self.store.get_all_groups()

    def all_group_id(self):
        # Public spelling of the builtin "All" pseudo-group id. The old window
        # called the private `_all_group_id()` from four places, which is how
        # the "All means None" rule leaked out of the store.
        # 内置"全部"伪分组 id 的公开写法。旧窗口从四处调用私有的 `_all_group_id()`，
        # "全部即 None"的规则正是这样从存储里泄漏出去的。
        return self.store._all_group_id()

    def is_all_group(self, group_id):
        # After close, answer without touching the database. Qt keeps delivering
        # queued signals and re-evaluating bindings while the window is being torn
        # down, and one of them asked this question after the connection was closed:
        # `sqlite3.ProgrammingError: Cannot operate on a closed database` was printed
        # from a timer callback on exit - harmless to the data, but a traceback in the
        # log on every shutdown that used a search.
        # 关闭之后不接触数据库地作答。窗口拆除期间 Qt 仍在投递排队信号并重估绑定，其中之一
        # 在连接关闭后问了这个问题：退出时一个定时器回调打印了
        # `sqlite3.ProgrammingError: Cannot operate on a closed database`——对数据无害，
        # 但每次用过搜索的退出都会在日志里留下一条回溯。
        if self._closed:
            return group_id is None
        return group_id is None or group_id == self.store._all_group_id()

    # ---- sending a sticker to another application / 把贴纸发送到其他应用 ----------
    #
    # This is the operation the application exists for, and it is one SEQUENCE with a
    # defined order. Copying and pasting are not two independent features:
    #
    #   1. put the sticker on the clipboard (text for a text sticker, the file as a URL
    #      for an image so a chat client can paste it as a picture);
    #   2. optionally ask the platform to deliver the paste keystroke.
    #
    # Doing them here rather than in a front-end means both front-ends send identically,
    # and it means the "did the paste land" question has one answer. The step that can
    # fail silently is step 2 — a hotkey may be swallowed, or the input backend may be
    # unavailable on this platform — so the result names which steps ran.
    #
    # 这是本应用存在的意义所在，而它是一个有确定顺序的"序列"。复制与粘贴不是两个独立功能：
    #
    #   1. 把贴纸放上剪贴板（文字贴纸放文本，图片贴纸放文件 URL，使聊天客户端能作为图片粘贴）；
    #   2. 可选地请平台投递粘贴按键。
    #
    # 在此而非在前端完成，意味着两个前端发送行为一致，也意味着"粘贴是否落地"只有一个答案。可能
    # 静默失败的是第 2 步——热键可能被吞掉，或输入后端在本平台不可用——因此结果会指明哪些步骤
    # 执行了。

    def clipboard_payload_for(self, emoji):
        # What should go on the clipboard for this row.
        #
        # Returned as a DESCRIPTION rather than applied here, because the clipboard is a
        # front-end concern: Qt owns it, and `core`/`backend` must not import Qt. The
        # front-end takes this description and performs it, which keeps the decision
        # ("text or file") in the testable layer and the mechanism in the Qt layer.
        # 返回"描述"而非在此应用，因为剪贴板属于前端关注点：Qt 拥有它，而 `core`/`backend`
        # 不得导入 Qt。前端取该描述并执行，使"文本还是文件"的决定留在可测试的层，而机制留在
        # Qt 层。
        if not emoji:
            return {"kind": "none"}
        text = emoji.get("text_content") or ""
        if text:
            return {"kind": "text", "text": text}
        path = self.store.emoji_filepath(emoji)
        if not path:
            return {"kind": "none"}
        return {"kind": "file", "path": path,
                "name": emoji.get("original_name", "")}

    def can_auto_send(self):
        # Whether this platform can deliver the paste keystroke.
        #
        # Asked through the platform layer so a front-end never has to test the OS
        # itself, and so the settings page's capability gate and this answer cannot
        # disagree — they read the same `supports()`.
        # 本平台能否投递粘贴按键。
        #
        # 经平台层询问，使前端无需自行判断操作系统，也使设置页的能力门控与本答案不会矛盾——它们
        # 读的是同一个 `supports()`。
        return bool(self.supports(settings_model.CAPABILITY_AUTO_INPUT))

    def input_backend(self):
        # The platform's input service, or a base instance that reports itself
        # unavailable. Resolved through `platform.service` so an unsupported platform
        # yields the base class rather than an AttributeError.
        # 平台的输入服务，或一个报告自身不可用的基类实例。经 `platform.service` 解析，使不受
        # 支持的平台给出基类而不是 AttributeError。
        from gifmanager import platform as platform_layer
        from gifmanager.platform.base import InputBackend

        return platform_layer.current().service("input", InputBackend)

    def auto_send_after(self, delay_ms=60):
        # Ask the platform to paste, after a short delay so the clipboard write settles.
        #
        # The delay is not superstition: the clipboard is owned by the OS and a paste
        # delivered in the same tick as the write can arrive before the new contents are
        # visible to the target, which pastes the PREVIOUS sticker.
        # 请平台粘贴，延迟一小段时间使剪贴板写入落地。
        #
        # 该延迟不是迷信：剪贴板由操作系统拥有，与写入同一时刻投递的粘贴可能在目标看到新内容之前
        # 到达，于是粘贴出"上一个"贴纸。
        if not self.can_auto_send():
            return {"ok": False, "reason": "this platform cannot send input"}
        backend = self.input_backend()
        if not getattr(backend, "available", False):
            return {"ok": False,
                    "reason": f"the input backend ({backend.name}) is unavailable"}
        try:
            if backend.focused_control_is_password():
                # Never type a sticker into a password box: the clipboard contents are
                # not what the user is about to enter, and pasting them is a leak.
                # 绝不把贴纸敲进密码框：剪贴板内容不是用户即将输入的东西，粘贴它就是泄露。
                return {"ok": False, "skipped": "password",
                        "reason": "the focused control is a password field"}
            delivered = backend.paste_to_foreground(delay_ms)
        except Exception as exc:
            log.exception("send: the input backend raised")
            return {"ok": False, "reason": str(exc)}
        return {"ok": bool(delivered),
                "reason": "" if delivered else "the paste keystroke was not delivered"}

    def default_group_id(self):
        return self.store.default_group_id()

    def stats(self, group_id=None, keyword=""):
        # Read-only counts for the status bar, so the front-end stops issuing
        # three queries of its own on every refresh.
        # 状态栏用的只读计数，使前端不再每次刷新都自行发三条查询。
        if group_id is None:
            total = self.store.count_image_emojis()
        else:
            total = self.store.count_emojis_in_group(group_id)
        matched = total if keyword else 0
        return {
            "group_id": group_id,
            "total": total,
            "keyword": keyword,
            "matched": matched,
            "all_total": self.store.count_all_emojis(),
        }

    def view(self, group_id=None, keyword=""):
        # The rows a front-end should display for a group (or the All view) /
        # 前端应为某分组（或"全部"视图）显示的行
        if self._closed:
            # A reload queued before shutdown must not query a closed connection.
            # 关闭前排队的重载不得查询已关闭的连接。
            return []
        if self.is_all_group(group_id):
            return self.store.get_all_emojis(keyword=keyword)
        return self.store.get_emojis_by_group(group_id, keyword=keyword)

    # ---- lifecycle / 生命周期 -------------------------------------------

    def is_closed(self):
        # True once `close()` has run. A front-end can ask this before a queued
        # refresh touches the store: Qt keeps delivering a debounced timer after the
        # window is torn down, and that timer used to reach a closed connection
        # (`sqlite3.ProgrammingError` in the log on every shutdown that used search).
        # `close()` 运行后为 True。前端可以在排队中的刷新触碰存储层之前询问它：Qt 会在
        # 窗口拆除之后继续投递防抖定时器，而那个定时器过去会碰到已关闭的连接（每次用过搜索
        # 的退出都会在日志里留下 `sqlite3.ProgrammingError`）。
        return bool(self._closed)

    def close(self):
        # Ordered teardown. The order matters and is documented here rather
        # than left to a caller: pending send copies reference files the store
        # owns, and the database must be closed after them.
        # 有序退出。顺序很重要，且在此记录而不是留给调用方：待清理的发送副本引用了
        # 存储持有的文件，数据库必须在它们之后关闭。
        if self._closed:
            return
        self._closed = True
        try:
            self.store.cleanup_send_temps()
        except Exception:
            log.exception("backend close: send-copy cleanup failed")
        try:
            self.store.close()
        except Exception:
            log.exception("backend close: store close failed")
        try:
            self.settings_store.sync()
        except Exception:
            log.exception("backend close: settings sync failed")
        with self._lock:
            self._subscribers.clear()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False


def _settings_path(data_dir):
    import os

    from gifmanager.backend.settings_store import SETTINGS_FILENAME

    return os.path.join(data_dir, SETTINGS_FILENAME)


def create_backend(data_dir=None, settings_store=None, log=True, **kwargs):
    # Build a backend with logging wired up. This is the entry point every
    # front-end (and every test) uses, so the log banner is printed exactly
    # once no matter which shell started.
    # 构建后端并接好日志。这是每个前端（以及每个测试）使用的入口，因此无论哪个外壳
    # 启动，日志横幅都只打印一次。
    if log:
        logging_setup.init_logger()
        logging_setup.install_excepthook()
        logging_setup.install_thread_excepthook()
    backend = Backend(data_dir=data_dir, settings_store=settings_store, **kwargs)
    log_settings(backend)
    return backend


def log_settings(backend):
    logger = logging_setup.get_logger()
    logger.info("=== %s %s ===", APP_NAME, __version__)
    logger.info("Settings file: %s", backend.settings_store.path
                if hasattr(backend.settings_store, "path") else "(memory)")
    logger.info("Data dir: %s", backend.data_dir)


def default_hotkey():
    # Binding a fresh install starts with / 全新安装使用的绑定
    return hotkey_core.HotkeyBinding(
        hotkey_core.DEFAULT_MODIFIERS, hotkey_core.DEFAULT_KEY)


__all__ = [
    "Backend",
    "CHANGE_LANGUAGE",
    "CHANGE_LIBRARY",
    "CHANGE_SETTINGS",
    "create_backend",
    "default_hotkey",
]
