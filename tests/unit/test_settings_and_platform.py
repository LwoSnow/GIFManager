"""Unit tests for the settings schema, the store and the platform layer.

设置 schema、存储与平台层的单元测试。
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class SettingsSchemaTests(unittest.TestCase):
    def test_defaults_match_the_documented_values(self):
        from gifmanager.core import settings

        s = settings.defaults()
        self.assertEqual(s.theme, "dark")
        self.assertEqual(s.language, "zh_CN")
        self.assertEqual(s.card_scale, 1.0)
        self.assertAlmostEqual(s.hover_zoom, 1.15)
        self.assertEqual(s.name_font_size, 10)
        self.assertTrue(s.auto_convert_gif)
        self.assertTrue(s.show_emoji_name)
        self.assertEqual(s.send_mode, settings.SEND_MODE_FILE)
        self.assertEqual(s.gif_render_mode, "auto")
        self.assertEqual(s.hotkey.key, "F10")

    def test_every_field_has_a_storage_key(self):
        from gifmanager.core import settings

        keys = settings.all_keys()
        self.assertEqual(len(keys), len(set(keys)))
        self.assertIn("theme", keys)
        self.assertIn("hotkey", keys)
        self.assertIn("window_geometry", keys)

    def test_legacy_gpu_render_migrates(self):
        from gifmanager.core import settings

        migrated = settings.migrate({"gpu_render": True})
        self.assertTrue(migrated["gpu_accel"])
        self.assertTrue(settings.from_mapping({"gpu_render": True}).gpu_accel)

    def test_legacy_hotkey_migrates(self):
        from gifmanager.core import settings

        s = settings.from_mapping({"hotkey_vk": 0, "hotkey_mods": 5})
        # vk == 0 meant unset, and the modifiers were reset too /
        # vk == 0 表示未设置，修饰键也一并重置
        self.assertEqual(s.hotkey.modifiers, 0)
        self.assertEqual(s.hotkey.key, "F10")

    def test_dirty_values_are_coerced_not_fatal(self):
        from gifmanager.core import settings

        s = settings.from_mapping({
            "theme": "neon",
            "card_scale": "not a number",
            "name_font_size": "9999",
            "hover_zoom": "0.1",
            "gpu_pref": "42",
            "send_mode": "9",
            "global_sort_by": "colour",
            "text_preview_limit_single": None,
            "show_emoji_name": "yes",
        })
        self.assertEqual(s.theme, "dark")
        self.assertEqual(s.card_scale, 1.0)
        self.assertEqual(s.name_font_size, settings.NAME_FONT_MAX)
        self.assertEqual(s.hover_zoom, settings.HOVER_ZOOM_MIN)
        self.assertLessEqual(s.gpu_pref, 2)
        self.assertEqual(s.send_mode, settings.SEND_MODE_FILE)
        self.assertEqual(s.global_sort_by, settings.SORT_TIME)
        self.assertEqual(s.text_preview_limit_single, 100)
        self.assertTrue(s.show_emoji_name)

    def test_round_trip_through_storage(self):
        from gifmanager.core import settings

        original = settings.AppSettings(
            theme="light", card_scale=1.5, send_mode=settings.SEND_MODE_IMAGE,
            hotkey=settings.hotkey_core.HotkeyBinding.parse("Ctrl+Alt+D"),
            gpu_adapters=("A", "B"), window_geometry=b"\x01\x02\x03")
        restored = settings.from_mapping(settings.to_mapping(original))
        self.assertEqual(restored.theme, original.theme)
        self.assertEqual(restored.card_scale, original.card_scale)
        self.assertEqual(restored.send_mode, original.send_mode)
        self.assertEqual(restored.hotkey, original.hotkey)
        self.assertEqual(restored.gpu_adapters, original.gpu_adapters)
        self.assertEqual(restored.window_geometry, original.window_geometry)

    def test_diff_reports_only_changes(self):
        from gifmanager.core import settings

        base = settings.defaults()
        changed = settings.diff(base, settings.AppSettings(theme="light"))
        self.assertEqual(changed, frozenset({"theme"}))
        self.assertEqual(settings.diff(base, base), frozenset())

    def test_recommended_thread_count(self):
        from gifmanager.core import settings

        self.assertEqual(settings.recommended_thread_count(4), 3)
        self.assertEqual(settings.recommended_thread_count(1),
                         settings.RECOMMENDED_THREAD_MIN)
        self.assertEqual(settings.recommended_thread_count(64),
                         settings.RECOMMENDED_THREAD_MAX)

    def test_thread_count_auto_round_trip(self):
        from gifmanager.core import settings

        recommended = settings.recommended_thread_count(8)
        # Leaving the recommendation in place stores 0, so another machine with
        # a different core count does not inherit this machine's choice.
        # 保持推荐值即存 0，使核心数不同的另一台机器不会继承本机的选择。
        self.assertEqual(settings.thread_count_to_stored(recommended, 8), 0)
        self.assertEqual(settings.thread_count_to_stored(3, 8), 3)
        self.assertEqual(settings.effective_thread_count(0, 8), recommended)
        self.assertEqual(settings.effective_thread_count(3, 8), 3)

    def test_effective_gif_limit(self):
        from gifmanager.core import settings

        auto = settings.AppSettings(gif_render_mode="auto", thread_count=2)
        self.assertGreaterEqual(settings.effective_gif_limit(auto, 8), 8)
        manual = settings.AppSettings(gif_render_mode="manual",
                                      gif_render_count=3)
        self.assertEqual(settings.effective_gif_limit(manual, 8), 3)

    def test_installer_asset_name(self):
        from gifmanager.core import settings

        self.assertEqual(settings.installer_asset_name((1, 0, 7)),
                         "GIFManager-Setup-1.0.7.exe")

    def test_label_keys(self):
        from gifmanager.core import settings

        self.assertEqual(settings.label_key("theme"), "theme_group")
        self.assertEqual(settings.label_key("window_geometry"), None)
        self.assertEqual(settings.label_key("nope"), None)


class SettingsStoreTests(unittest.TestCase):
    def test_memory_store(self):
        from gifmanager.backend import MemorySettingsStore

        store = MemorySettingsStore({"a": 1})
        self.assertEqual(store.read_all(), {"a": 1})
        store.write_many({"b": 2})
        self.assertEqual(store.read_all(), {"a": 1, "b": 2})

    def test_json_store_round_trip(self):
        from gifmanager.backend.settings_store import JsonSettingsStore

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "settings.json")
            store = JsonSettingsStore(path)
            self.assertTrue(store.write_many({"theme": "light", "n": 3}))
            fresh = JsonSettingsStore(path)
            self.assertEqual(fresh.read_all()["theme"], "light")
            self.assertEqual(fresh.read_all()["n"], 3)

    def test_json_store_survives_a_corrupt_file(self):
        from gifmanager.backend.settings_store import JsonSettingsStore

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "settings.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{ this is not json")
            store = JsonSettingsStore(path)
            # Defaults instead of an exception / 回退默认值而非抛异常
            self.assertEqual(store.read_all(), {})
            self.assertTrue(store.write_many({"theme": "dark"}))
            self.assertEqual(JsonSettingsStore(path).read_all()["theme"], "dark")

    def test_json_store_round_trips_bytes(self):
        from gifmanager.backend.settings_store import JsonSettingsStore

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "settings.json")
            store = JsonSettingsStore(path)
            store.write_many({"window_geometry": b"\x00\xff\x10"})
            self.assertEqual(
                JsonSettingsStore(path).read_all()["window_geometry"],
                b"\x00\xff\x10")

    def test_write_is_atomic_no_temp_files_left(self):
        from gifmanager.backend.settings_store import JsonSettingsStore

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "settings.json")
            store = JsonSettingsStore(path)
            store.write_many({"theme": "dark"})
            store.write_many({"theme": "light"})
            leftovers = [n for n in os.listdir(tmp) if n.startswith(".settings-")]
            self.assertEqual(leftovers, [])


class PlatformTests(unittest.TestCase):
    def test_a_backend_is_selected(self):
        from gifmanager import platform as platform_layer

        report = platform_layer.describe()
        self.assertTrue(report["backend_module"].startswith("gifmanager.platform."))
        self.assertIn(report["platform_key"], ("win32", "darwin", "linux",
                                               "generic"))

    def test_every_service_resolves(self):
        from gifmanager import platform as platform_layer

        for name in platform_layer.SERVICE_TYPES:
            service = platform_layer.service(name)
            self.assertTrue(hasattr(service, "name"), name)
            self.assertIsInstance(service.available, bool, name)

    def test_no_service_raises_on_a_supported_call(self):
        from gifmanager import platform as platform_layer
        from gifmanager.core import hotkeys

        # A capability query must always answer, whether or not the platform
        # implements the feature. / 无论平台是否实现该功能，能力查询都必须有答案。
        binding = hotkeys.HotkeyBinding.parse("Ctrl+Shift+F10")
        try:
            platform_layer.hotkeys().register("probe", binding, lambda: None)
        finally:
            platform_layer.hotkeys().unregister_all()

    def test_autostart_command_quoting(self):
        from gifmanager import platform as platform_layer

        service = platform_layer.autostart()
        command = service.command_for(r"C:\Program Files\App\app.exe",
                                      ["--flag", "plain"])
        self.assertIn('"C:\\Program Files\\App\\app.exe"', command)
        self.assertIn("plain", command)

    def test_single_instance_command_mailbox(self):
        # A second launch must be able to deliver "toggle" to the running instance.
        # The Windows backend uses a directory of one-shot command files; this checks
        # the mailbox contract end to end (and that acquire/release leave nothing
        # behind) without needing a second process.
        # 第二次启动必须能把 "toggle" 投递给运行中的实例。Windows 后端用一次性命令文件目录；
        # 本测试端到端检查邮箱契约（以及 acquire/release 不留下任何东西），无需第二个进程。
        from gifmanager import platform as platform_layer

        service = platform_layer.single_instance()
        if not getattr(service, "available", False):
            self.skipTest("this platform has no single-instance backend")
        notify = getattr(service, "notify", None)
        if not callable(notify) or not hasattr(service, "command_dir"):
            self.skipTest("this backend has no command mailbox")

        name = "GIFManagerMailboxTest"
        acquired, handle = service.acquire(name)
        try:
            self.assertTrue(acquired)
            if not hasattr(handle, "drain"):
                self.skipTest("the handle cannot deliver commands")
            self.assertEqual(handle.drain(), [])
            self.assertTrue(service.notify(name, "toggle"))
            self.assertTrue(service.notify(name, "show"))
            self.assertEqual(sorted(handle.drain()), ["show", "toggle"])
            # Drained means gone: a command must be delivered exactly once.
            # 已取出即消失：一条命令必须恰好投递一次。
            self.assertEqual(handle.drain(), [])
        finally:
            service.release(handle)

    def test_paths_are_absolute(self):
        from gifmanager import platform as platform_layer

        for name in ("user_data_dir", "user_cache_dir", "user_log_dir"):
            value = getattr(platform_layer.paths, name)()
            self.assertTrue(os.path.isabs(value), name)

    def test_process_helpers(self):
        from gifmanager.platform import process

        self.assertIsInstance(process.no_window_kwargs(), dict)
        self.assertIsNone(process.find_executable("definitely-not-a-program"))
        found = process.find_executable("python") or process.find_executable(
            "python3")
        if found:
            completed = process.run_capture([found, "-c", "print(42)"], timeout=30)
            self.assertEqual(completed.returncode, 0)
            self.assertEqual(process.decode_output(completed.stdout).strip(), "42")


class LegacyAdoptionTests(unittest.TestCase):
    # The 1.0.6 -> 2.0 upgrade path: the first run must bring the old library over,
    # leave the old directory working, and do it without copying image bytes when
    # the filesystem allows hard links.
    # 1.0.6 -> 2.0 的升级路径：首次运行必须把旧库带过来、让旧目录仍然可用，并在文件系统
    # 允许硬链接时不去复制图片字节。

    def test_first_run_adopts_the_legacy_library(self):
        from unittest import mock

        from PIL import Image

        from gifmanager.backend.app import Backend
        from gifmanager.backend.settings_store import MemorySettingsStore
        from gifmanager.core import paths
        from gifmanager.core.store.repository import Store

        with tempfile.TemporaryDirectory() as tmp:
            legacy = os.path.join(tmp, "legacy")
            target = os.path.join(tmp, "current")
            os.makedirs(legacy)
            old_store = Store(data_dir=legacy)
            try:
                group_id = old_store.create_group("旧分组", "image")
                png = os.path.join(tmp, "one.png")
                Image.new("RGB", (8, 8), (10, 20, 30)).save(png)
                old_store.import_emoji(group_id, png, auto_convert=False)
            finally:
                old_store.close()

            class _Backend(Backend):
                # Point the candidate scan at the synthetic library instead of the
                # developer's real one.
                # 把候选扫描指向合成素材库，而不是开发者的真实素材库。
                def _legacy_library_candidates(self):
                    return [legacy]

            with mock.patch.dict(os.environ, {paths.DATA_DIR_ENV: target}):
                progress_calls = []
                backend = _Backend(
                    settings_store=MemorySettingsStore(),
                    adoption_progress=lambda done, total: progress_calls.append(
                        (done, total)))
                try:
                    self.assertTrue(progress_calls,
                                    "adoption reported no progress at all")
                    self.assertEqual(progress_calls[0][0], 0)
                    self.assertEqual(progress_calls[-1][0],
                                     progress_calls[-1][1],
                                     progress_calls[-1])
                    self.assertEqual(backend.legacy_library_source, legacy)
                    names = [g["name"] for g in backend.store.get_all_groups()]
                    self.assertIn("旧分组", names)
                    rows = backend.store.get_emojis_by_group(group_id)
                    self.assertEqual(len(rows), 1)
                    copied = backend.store.emoji_filepath(rows[0])
                    self.assertTrue(copied and os.path.isfile(copied))
                    # The legacy directory is untouched: same database, same file.
                    # 旧目录保持原样：同样的数据库、同样的文件。
                    self.assertTrue(
                        os.path.isfile(os.path.join(legacy, "emoji.db")))
                    self.assertTrue(os.path.isfile(
                        os.path.join(legacy, "emojis", "旧分组",
                                     os.path.basename(copied))))
                finally:
                    backend.close()

    def test_cancelled_adoption_is_retried_on_the_next_start(self):
        # Cancelling must not leave a half-migrated library that looks complete: the
        # marker plus the empty database the store creates is what lets the next start
        # delete that empty database and try again.
        # 取消不得留下一个看起来已完成的半迁移库：标记加上打开存储时创建的空库，正是让下次
        # 启动删掉空库并重试的东西。
        import threading
        from unittest import mock

        from PIL import Image

        from gifmanager.backend.app import Backend
        from gifmanager.backend.settings_store import MemorySettingsStore
        from gifmanager.core import paths
        from gifmanager.core.store.repository import Store

        with tempfile.TemporaryDirectory() as tmp:
            legacy = os.path.join(tmp, "legacy")
            target = os.path.join(tmp, "current")
            os.makedirs(legacy)
            old_store = Store(data_dir=legacy)
            try:
                group_id = old_store.create_group("旧分组", "image")
                png = os.path.join(tmp, "one.png")
                Image.new("RGB", (8, 8), (10, 20, 30)).save(png)
                old_store.import_emoji(group_id, png, auto_convert=False)
            finally:
                old_store.close()

            class _Backend(Backend):
                def _legacy_library_candidates(self):
                    return [legacy]

            cancel = threading.Event()
            cancel.set()
            with mock.patch.dict(os.environ, {paths.DATA_DIR_ENV: target}):
                first = _Backend(settings_store=MemorySettingsStore(),
                                 adoption_cancel=cancel)
                try:
                    self.assertTrue(first.legacy_library_cancelled)
                    self.assertEqual(first.legacy_library_source, "")
                    self.assertTrue(os.path.isfile(
                        os.path.join(target, ".adoption-incomplete")))
                    self.assertEqual(first.store.get_emojis_by_group(group_id),
                                     [])
                finally:
                    first.close()

                second = _Backend(settings_store=MemorySettingsStore())
                try:
                    self.assertEqual(second.legacy_library_source, legacy)
                    self.assertFalse(os.path.isfile(
                        os.path.join(target, ".adoption-incomplete")))
                    self.assertEqual(
                        len(second.store.get_emojis_by_group(group_id)), 1)
                finally:
                    second.close()

    def test_qq_emoji_account_scan(self):
        # The QQ layout is a Windows fact; on other systems the scanner reports no
        # accounts, which is the same thing the dialog needs.
        # QQ 布局是 Windows 的事实；其它系统上扫描器报告没有账号，这正是对话框需要的。
        if os.name != "nt":
            self.skipTest("the QQ layout is Windows-specific")
        from gifmanager.platform import windows

        with tempfile.TemporaryDirectory() as documents:
            ori = os.path.join(documents, "Tencent Files", "123456", "nt_qq",
                               "nt_data", "Emoji", "personal_emoji", "Ori")
            os.makedirs(ori)
            for name, payload in (("a.gif", b"GIF89a" + b"\x00" * 8),
                                  ("b.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)):
                with open(os.path.join(ori, name), "wb") as handle:
                    handle.write(payload)
            with open(os.path.join(ori, "notes.txt"), "w") as handle:
                handle.write("not an image")
            # An account without a personal emoji folder must be skipped.
            # 没有个人表情目录的账号必须被跳过。
            os.makedirs(os.path.join(documents, "Tencent Files", "654321",
                                     "nt_qq"))
            accounts = windows.qq_emoji_accounts(documents)
            self.assertEqual(len(accounts), 1, accounts)
            self.assertEqual(accounts[0]["qq"], "123456")
            self.assertEqual(accounts[0]["count"], 2)
            self.assertTrue(accounts[0]["path"].endswith("Ori"))

    def test_qq_scan_of_a_missing_tree_is_empty(self):
        if os.name != "nt":
            self.skipTest("the QQ layout is Windows-specific")
        from gifmanager.platform import windows

        with tempfile.TemporaryDirectory() as documents:
            self.assertEqual(windows.qq_emoji_accounts(documents), [])


class ConversionCoreTests(unittest.TestCase):
    # The conversion API is split for the GUI: `conversion_plan` scans one group,
    # `convert_rows_to_gif` converts a batch. The all-at-once entry point must keep
    # working on top of them.
    # 转换 API 为 GUI 拆开：`conversion_plan` 扫描一个分组，`convert_rows_to_gif` 转换
    # 一批。一次性入口必须在其上继续工作。

    def _store_with_png(self, directory, name="one.png"):
        from PIL import Image

        from gifmanager.core.store.repository import Store

        store = Store(data_dir=directory)
        group_id = store.create_group("转换测试", "image")
        png = os.path.join(directory, name)
        Image.new("RGB", (16, 16), (30, 60, 90)).save(png)
        store.import_emoji(group_id, png, auto_convert=False)
        return store, group_id

    def test_plan_and_batch_convert_one_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, group_id = self._store_with_png(tmp)
            try:
                plan = store.conversion_plan(group_id)
                self.assertEqual(len(plan), 1)
                converted, failed, deduped = store.convert_rows_to_gif(plan)
                self.assertEqual((converted, failed, deduped), (1, 0, 0))
                rows = store.get_emojis_by_group(group_id)
                self.assertEqual(len(rows), 1)
                self.assertTrue(rows[0]["filename"].endswith(".gif"))
                self.assertEqual(store.conversion_plan(group_id), [])
            finally:
                store.close()

    def test_library_entry_point_keeps_the_progress_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, _group_id = self._store_with_png(tmp)
            calls = []
            try:
                result = store.convert_library_to_gif(
                    progress_cb=lambda index, total, name: calls.append(
                        (index, total, name)))
            finally:
                store.close()
            self.assertEqual(result, (1, 0, 0))
            self.assertEqual(calls[-1], (1, 1, ""))
            self.assertEqual(len(calls), 2)


class BatchImportTests(unittest.TestCase):
    # The batch path used to report a COUNT of failures and ignored cancellation
    # until the whole batch finished. Both are now part of its contract.
    # 批量路径过去只报告失败"计数"，并且要等整批结束才响应取消。两者现在都是其契约的一部分。

    def _store_with_group(self, directory):
        from gifmanager.core.store.repository import Store

        store = Store(data_dir=directory)
        return store, store.create_group("批量", "image")

    def test_failures_name_the_file(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            store, group_id = self._store_with_group(tmp)
            try:
                good = os.path.join(tmp, "good.png")
                Image.new("RGB", (12, 12), (10, 20, 30)).save(good)
                # A directory with an image extension passes the extension filter
                # and then fails the copy, which is the only failure this path can
                # still hit: an unreadable *file* falls back to "store original"
                # by design.
                # 一个带图片扩展名的"目录"能通过扩展名过滤、随后在复制时失败，这是该路径
                # 仍会遇到的唯一失败：读不出的"文件"按设计会回退为"存原样"。
                broken = os.path.join(tmp, "broken.png")
                os.makedirs(broken)
                failures = []
                imported, duplicated = store.import_emojis_batch(
                    group_id, [good, broken], auto_convert=True,
                    failures=failures)
                self.assertEqual(imported, 1)
                self.assertEqual(duplicated, 0)
                self.assertTrue(failures, "no failure was recorded")
                self.assertTrue(any(os.path.basename(path) == "broken.png"
                                    for path, _message in failures), failures)
                self.assertTrue(all(str(message).strip()
                                    for _path, message in failures), failures)
                self.assertEqual(len(store.get_emojis_by_group(group_id)), 1)
            finally:
                store.close()

    def test_cancel_stops_before_converting(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            store, group_id = self._store_with_group(tmp)
            paths = []
            try:
                for index in range(3):
                    path = os.path.join(tmp, f"c{index}.png")
                    Image.new("RGB", (10, 10), (index * 30, 30, 30)).save(path)
                    paths.append(path)
                imported, duplicated = store.import_emojis_batch(
                    group_id, paths, cancel=lambda: True)
                self.assertEqual((imported, duplicated), (0, 0))
                self.assertEqual(store.get_emojis_by_group(group_id), [])
            finally:
                store.close()


class PasswordProbeTests(unittest.TestCase):
    # Auto-paste must refuse a password field. The platform answer is a plain bool;
    # the base class answers False where the concept does not exist.
    # 自动粘贴必须拒绝密码框。平台答案是普通布尔值；没有该概念的平台由基类返回 False。

    def test_base_backend_reports_false(self):
        from gifmanager.platform.base import InputBackend

        self.assertFalse(InputBackend().focused_control_is_password())

    def test_windows_probe_returns_a_bool(self):
        if os.name != "nt":
            self.skipTest("password-field inspection is Windows-specific")
        from gifmanager.platform import windows

        self.assertIsInstance(
            windows.WindowsInput().focused_control_is_password(), bool)


class X11HotkeyPumpTests(unittest.TestCase):
    # The X11 backend used to grab the combination and never read the resulting
    # KeyPress: the settings page said "registered", but nothing ever fired.
    # These tests drive the pump with a fake Xlib, independent of a real server.
    # X11 后端过去只抓取组合键、从不读取产生的 KeyPress：设置页显示"已注册"，但永不
    # 触发。这些测试用假 Xlib 驱动事件泵，不依赖真实服务器。

    def test_keypress_with_lock_state_reaches_the_callback(self):
        import ctypes
        import threading
        import time

        from gifmanager.platform import linux

        backend = linux.X11HotkeyBackend()
        fired = threading.Event()

        event = linux._XKeyEvent()
        event.type = 2  # KeyPress / 按键按下
        event.keycode = 65
        event.state = linux.CONTROL_MASK | linux.LOCK_MASK

        class FakeLib:
            def XPending(self, _display):
                return 0 if fired.is_set() else 1

            def XNextEvent(self, _display, buffer):
                ctypes.memmove(buffer, ctypes.byref(event),
                               ctypes.sizeof(event))
                return 0

        backend._x11.lib = FakeLib()
        backend._x11.display = object()
        backend._bindings = [{
            "keycode": 65,
            "mods": linux.CONTROL_MASK,
            "callback": fired.set,
        }]
        backend._start_listener()
        try:
            self.assertTrue(fired.wait(1.0),
                            "the KeyPress never reached the callback")
        finally:
            backend._stop_listener()

    def test_a_different_key_is_ignored(self):
        import ctypes
        import threading
        import time

        from gifmanager.platform import linux

        backend = linux.X11HotkeyBackend()
        fired = threading.Event()
        calls = []

        event = linux._XKeyEvent()
        event.type = 2
        event.keycode = 99
        event.state = 0

        class FakeLib:
            def XPending(self, _display):
                return 0 if calls else 1

            def XNextEvent(self, _display, buffer):
                ctypes.memmove(buffer, ctypes.byref(event),
                               ctypes.sizeof(event))
                calls.append(1)
                return 0

        backend._x11.lib = FakeLib()
        backend._x11.display = object()
        backend._bindings = [{
            "keycode": 65,
            "mods": 0,
            "callback": fired.set,
        }]
        backend._start_listener()
        try:
            time.sleep(0.15)
            self.assertFalse(fired.is_set())
        finally:
            backend._stop_listener()


if __name__ == "__main__":
    unittest.main(verbosity=2)
