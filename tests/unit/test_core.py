"""Unit tests for the core layer.

Nothing here imports PySide6, which is the point: the core layer must be
exercisable without a GUI toolkit.

核心层的单元测试。

此处不导入 PySide6，这正是重点：核心层必须能在没有界面工具包的情况下被演练。
"""
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class VersionTests(unittest.TestCase):
    def test_parse_valid(self):
        from gifmanager.core import version

        self.assertEqual(version.parse_version("1.2.3"), (1, 2, 3))
        self.assertEqual(version.parse_version(" 10.0.7 "), (10, 0, 7))

    def test_parse_invalid(self):
        from gifmanager.core import version

        for bad in ("1.2", "1.2.3.4", "a.b.c", "", None, 123):
            self.assertIsNone(version.parse_version(bad), bad)

    def test_compare(self):
        from gifmanager.core import version

        self.assertEqual(version.cmp_version("1.0.6", "1.0.6"), 0)
        self.assertEqual(version.cmp_version("1.0.7", "1.0.6"), 1)
        self.assertEqual(version.cmp_version("1.0.6", "1.2.0"), -1)
        self.assertEqual(version.cmp_version("2.0.0", "1.99.99"), 1)

    def test_compare_rejects_garbage(self):
        from gifmanager.core import version

        with self.assertRaises(ValueError):
            version.cmp_version("nope", "1.0.0")

    def test_is_newer_never_raises(self):
        from gifmanager.core import version

        self.assertTrue(version.is_newer("1.0.7", "1.0.6"))
        self.assertFalse(version.is_newer("junk", "1.0.6"))
        self.assertFalse(version.is_newer("1.0.6", "1.0.6"))

    def test_setup_name_round_trip(self):
        from gifmanager.core import version

        name = version.parse_setup_name("GIFManager-Setup-1.2.3.exe")
        self.assertEqual(name, (1, 2, 3))
        self.assertEqual(version.format_version(name), "1.2.3")
        self.assertIsNone(version.parse_setup_name("other-1.2.3.exe"))


class HotkeyTests(unittest.TestCase):
    def test_parse_and_describe(self):
        from gifmanager.core import hotkeys

        binding = hotkeys.HotkeyBinding.parse("Ctrl+Shift+F10")
        self.assertEqual(binding.modifiers,
                         hotkeys.MOD_CTRL | hotkeys.MOD_SHIFT)
        self.assertEqual(binding.key, "F10")
        self.assertEqual(binding.describe(), "Ctrl+Shift+F10")

    def test_parse_accepts_separators_and_aliases(self):
        from gifmanager.core import hotkeys

        for text in ("Ctrl-Shift-F10", "ctrl shift f10", "Control+Shift+F10"):
            binding = hotkeys.HotkeyBinding.parse(text)
            self.assertEqual(binding.key, "F10", text)
            self.assertEqual(binding.modifiers,
                             hotkeys.MOD_CTRL | hotkeys.MOD_SHIFT, text)

    def test_unset_binding(self):
        from gifmanager.core import hotkeys

        binding = hotkeys.HotkeyBinding.parse("")
        self.assertFalse(binding.is_set)
        self.assertFalse(binding.is_valid)
        self.assertEqual(binding.describe(), "")

    def test_modifier_alone_is_not_a_hotkey(self):
        from gifmanager.core import hotkeys

        self.assertFalse(hotkeys.HotkeyBinding.parse("Ctrl+Alt").is_valid)

    def test_unknown_key_is_rejected(self):
        from gifmanager.core import hotkeys

        self.assertFalse(hotkeys.HotkeyBinding.parse("Ctrl+Banana").is_set)

    def test_meta_label_is_per_platform(self):
        from gifmanager.core import hotkeys

        binding = hotkeys.HotkeyBinding(hotkeys.MOD_META, "K")
        self.assertEqual(binding.describe("win32"), "Win+K")
        self.assertEqual(binding.describe("darwin"), "Cmd+K")
        self.assertEqual(binding.describe("linux"), "Super+K")

    def test_storage_round_trip(self):
        from gifmanager.core import hotkeys

        binding = hotkeys.HotkeyBinding.parse("Ctrl+Alt+J")
        restored = hotkeys.HotkeyBinding.from_storage(binding.to_storage())
        self.assertEqual(restored, binding)

    def test_from_storage_rejects_junk(self):
        from gifmanager.core import hotkeys

        self.assertEqual(hotkeys.HotkeyBinding.from_storage(None).key, "F10")
        self.assertEqual(hotkeys.HotkeyBinding.from_storage({}).key, "F10")
        self.assertEqual(
            hotkeys.HotkeyBinding.from_storage({"key": "nope"}).key, "F10")

    def test_migrate_qt_binding(self):
        from gifmanager.core import hotkeys

        # A Qt key of 0 meant "unset", and the modifiers were reset too.
        # Qt 按键值为 0 表示"未设置"，修饰键也一并重置。
        migrated = hotkeys.migrate_qt_binding(5, 0)
        self.assertEqual(migrated.modifiers, 0)
        self.assertEqual(migrated.key, "F10")
        named = hotkeys.migrate_qt_binding(2, 0x42, portable_key="B")
        self.assertEqual(named.key, "B")
        self.assertEqual(named.modifiers, hotkeys.MOD_ALT)


class GpuTests(unittest.TestCase):
    def test_classify_discrete(self):
        from gifmanager.core import gpu

        for name in ("NVIDIA GeForce RTX 4060 Laptop GPU",
                     "AMD Radeon RX 7900 XTX",
                     "Intel(R) Arc(TM) A770 Graphics"):
            self.assertEqual(gpu.classify_adapter(name), gpu.PREF_HIGH, name)

    def test_classify_integrated(self):
        from gifmanager.core import gpu

        for name in ("Intel(R) UHD Graphics 630",
                     "AMD Radeon 780M",
                     "Radeon(TM) Graphics",
                     "Microsoft Basic Display Adapter"):
            self.assertEqual(gpu.classify_adapter(name), gpu.PREF_POWER, name)

    def test_classify_unknown(self):
        from gifmanager.core import gpu

        self.assertIsNone(gpu.classify_adapter(""))
        self.assertIsNone(gpu.classify_adapter("Some Future Adapter"))

    def test_arc_is_discrete_despite_intel(self):
        # Ordering regression: the integrated hints once swallowed Arc.
        # 顺序回归：集显特征词曾吞掉 Arc。
        from gifmanager.core import gpu

        self.assertEqual(
            gpu.classify_adapter("Intel(R) Arc(TM) A770 Graphics"),
            gpu.PREF_HIGH)

    def test_clamp(self):
        from gifmanager.core import gpu

        self.assertEqual(gpu.clamp_preference("2"), gpu.PREF_HIGH)
        self.assertEqual(gpu.clamp_preference(99), gpu.PREF_SYSTEM)
        self.assertEqual(gpu.clamp_preference(None), gpu.PREF_SYSTEM)

    def test_parse_windows_value(self):
        from gifmanager.core import gpu

        self.assertEqual(gpu.parse_windows_value("GpuPreference=2;"), gpu.PREF_HIGH)
        self.assertEqual(gpu.parse_windows_value("GpuPreference=9;"), None)
        self.assertEqual(gpu.parse_windows_value(""), None)

    def test_should_apply_never_removes_on_startup(self):
        from gifmanager.core import gpu

        # A stored SYSTEM value on the startup path means "never chosen", not
        # "delete whatever the OS has".
        # 启动路径上存储的 SYSTEM 意为"从未选择"，而非"删掉系统里的任何设置"。
        apply, allow_removal = gpu.should_apply(
            gpu.PREF_HIGH, gpu.PREF_SYSTEM, True, explicit=False)
        self.assertFalse(apply)
        self.assertFalse(allow_removal)
        apply, allow_removal = gpu.should_apply(
            gpu.PREF_HIGH, gpu.PREF_SYSTEM, True, explicit=True)
        self.assertTrue(apply)
        self.assertTrue(allow_removal)

    def test_should_apply_skips_unchanged(self):
        from gifmanager.core import gpu

        apply, _ = gpu.should_apply(gpu.PREF_HIGH, gpu.PREF_HIGH, True, False)
        self.assertFalse(apply)

    def test_wants_override_off_when_disabled(self):
        from gifmanager.core import gpu

        self.assertFalse(gpu.wants_override(False, gpu.PREF_HIGH))
        self.assertTrue(gpu.wants_override(True, gpu.PREF_HIGH))


class GridLayoutTests(unittest.TestCase):
    def test_row_major_and_flatten_are_inverse(self):
        from gifmanager.core import grid_layout

        ids = list(range(1, 11))
        for columns in (1, 2, 3, 4, 7):
            self.assertEqual(
                grid_layout.flatten_columns(
                    grid_layout.row_major_columns(ids, columns)),
                ids, columns)

    def test_row_major_shape(self):
        from gifmanager.core import grid_layout

        columns = grid_layout.row_major_columns([1, 2, 3, 4, 5], 3)
        self.assertEqual(columns, [[1, 4], [2, 5], [3]])

    def test_row_major_zero_columns_is_one(self):
        from gifmanager.core import grid_layout

        self.assertEqual(grid_layout.row_major_columns([1, 2], 0), [[1, 2]])

    def test_distribute_evenly(self):
        from gifmanager.core import grid_layout

        self.assertEqual(grid_layout.distribute_evenly(7, 3), [3, 3, 1])
        self.assertEqual(grid_layout.distribute_evenly(0, 3), [0, 0, 0])

    def test_uniform_rects_fits_the_width(self):
        from gifmanager.core import grid_layout

        rects, height, per_row = grid_layout.uniform_rects(
            20, 100, 120, 8, 500)
        self.assertEqual(per_row, 4)
        self.assertEqual(len(rects), 20)
        for rect in rects.values():
            self.assertLessEqual(rect[0] + rect[2], 500)
        # 5 rows of 120 plus 4 gaps of 8 / 5 行 120 加 4 个 8 的间隔
        self.assertEqual(height, 5 * 120 + 4 * 8)

    def test_uniform_rects_never_zero_columns(self):
        from gifmanager.core import grid_layout

        _rects, _height, per_row = grid_layout.uniform_rects(
            3, 200, 200, 8, 50)
        self.assertEqual(per_row, 1)

    def test_compact_renumber(self):
        from gifmanager.core import grid_layout

        self.assertEqual(
            grid_layout.compact_renumber([0, 2, 5]), {0: 0, 2: 1, 5: 2})

    def test_visual_order(self):
        from gifmanager.core import grid_layout

        rows = [
            {"id": 1, "col_index": 1, "sort_order": 0},
            {"id": 2, "col_index": 0, "sort_order": 5},
            {"id": 3, "col_index": 0, "sort_order": 1},
        ]
        self.assertEqual([r["id"] for r in grid_layout.visual_order(rows)],
                         [3, 2, 1])

    def test_pack_columns_keeps_user_sorted(self):
        from gifmanager.core import grid_layout

        rows = [
            {"id": 1, "col_index": 2, "user_sorted": 1},
            {"id": 2, "col_index": 0, "user_sorted": 0},
        ]
        columns = grid_layout.pack_columns(rows, 500, 8, lambda _r: 100)
        ids = {index: [row["id"] for row in rows_in_column]
               for index, rows_in_column in columns.items()}
        # A row the user placed stays in its column, and the unplaced row opens
        # a NEW column beside it because the width allows it — `col_index: 0` on
        # an unplaced row is a default, not a placement.
        # 用户已放置的行留在原列；未放置的行因宽度允许而在其旁边"新开"一列——
        # 未放置行上的 `col_index: 0` 是默认值而非放置结果。
        self.assertEqual(ids, {2: [1], 3: [2]})

    def test_pack_columns_opens_a_new_column_when_it_fits(self):
        from gifmanager.core import grid_layout

        rows = [
            {"id": 1, "col_index": 0, "user_sorted": 1},
            {"id": 2, "col_index": 0, "user_sorted": 0},
        ]
        # Two 80 px cards with an 8 px gap fit in 200 px, so the unplaced card
        # gets its own column instead of being stacked on the first.
        # 两张 80px 卡片加 8px 间隔在 200px 内放得下，因此未放置的卡片会另开一列，
        # 而不是叠在第一列上。
        columns = grid_layout.pack_columns(rows, 200, 8, lambda _r: 80)
        self.assertEqual(sorted(columns), [0, 1])

    def test_pack_columns_stacks_when_the_width_is_exhausted(self):
        from gifmanager.core import grid_layout

        rows = [
            {"id": 1, "col_index": 0, "user_sorted": 1},
            {"id": 2, "col_index": 0, "user_sorted": 0},
        ]
        columns = grid_layout.pack_columns(rows, 90, 8, lambda _r: 80)
        self.assertEqual(sorted(columns), [0])
        self.assertEqual(len(columns[0]), 2)

    def test_merge_columns_returns_none_when_nothing_to_merge(self):
        from gifmanager.core import grid_layout

        rows = [{"id": 1, "col_index": 0, "sort_order": 0}]
        self.assertIsNone(
            grid_layout.merge_columns(rows, [9], [0]))

    def test_merge_columns_balances(self):
        from gifmanager.core import grid_layout

        rows = [
            {"id": 1, "col_index": 0, "sort_order": 0},
            {"id": 2, "col_index": 1, "sort_order": 0},
            {"id": 3, "col_index": 1, "sort_order": 1},
            {"id": 4, "col_index": 2, "sort_order": 0},
        ]
        columns = grid_layout.merge_columns(rows, [2], [0, 1])
        self.assertNotIn(2, columns)
        self.assertEqual(sum(len(v) for v in columns.values()), 4)

    def test_hit_test_prefers_last(self):
        from gifmanager.core import grid_layout

        rects = {"a": (0, 0, 10, 10), "b": (0, 0, 10, 10)}
        self.assertEqual(grid_layout.hit_test(rects, 5, 5), "b")
        self.assertIsNone(grid_layout.hit_test(rects, 50, 50))

    def test_fit_column_count_follows_the_available_width(self):
        from gifmanager.core import grid_layout

        rows = [{"id": index} for index in range(9)]
        # 3 columns of 100 + 2 gaps of 8 = 316; 4 would need 424.
        # 3 列 100 加 2 个 8 的间隔 = 316；4 列需要 424。
        self.assertEqual(
            grid_layout.fit_column_count(rows, 316, 8, lambda _r: 100), 3)
        self.assertEqual(
            grid_layout.fit_column_count(rows, 423, 8, lambda _r: 100), 3)
        self.assertEqual(
            grid_layout.fit_column_count(rows, 424, 8, lambda _r: 100), 4)
        # A viewport narrower than one card still gets one column, not zero.
        # 比一张卡还窄的视口仍得到一列，而不是零列。
        self.assertEqual(
            grid_layout.fit_column_count(rows, 40, 8, lambda _r: 100), 1)

    def test_fit_column_count_uses_each_column_widest_card(self):
        from gifmanager.core import grid_layout

        rows = [{"id": 0}, {"id": 1}]
        widths = {0: 300, 1: 100}
        # Two columns: 300 + 100 + 8 = 408. One column: max(300, 100) = 300.
        # (Below MIN_CARD_WIDTH the width is clamped, which is why 100 is used here.)
        # 两列：300 + 100 + 8 = 408。一列：max(300, 100) = 300。
        # （低于 MIN_CARD_WIDTH 的宽度会被钳制，因此这里用 100。）
        self.assertEqual(
            grid_layout.fit_column_count(rows, 407, 8, lambda r: widths[r["id"]]), 1)
        self.assertEqual(
            grid_layout.fit_column_count(rows, 408, 8, lambda r: widths[r["id"]]), 2)

    def test_total_height_and_width(self):
        from gifmanager.core import grid_layout

        rects = {"a": (0, 0, 10, 10), "b": (20, 30, 10, 10)}
        self.assertEqual(grid_layout.total_height(rects), 40)
        self.assertEqual(grid_layout.total_width(rects), 30)
        self.assertEqual(grid_layout.total_height({}), 0)


class FileOpsTests(unittest.TestCase):
    def test_md5_matches_hashlib(self):
        import hashlib
        import tempfile

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "blob.bin")
            payload = os.urandom(300_000)
            with open(path, "wb") as handle:
                handle.write(payload)
            self.assertEqual(fileops.file_md5(path),
                             hashlib.md5(payload).hexdigest())

    def test_unique_path_avoids_collision(self):
        import tempfile

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            first = os.path.join(tmp, "a.gif")
            open(first, "wb").close()
            resolved = fileops.unique_path(tmp, "a.gif")
            self.assertEqual(os.path.basename(resolved), "a_1.gif")
            open(resolved, "wb").close()
            self.assertEqual(
                os.path.basename(fileops.unique_path(tmp, "a.gif")), "a_2.gif")

    def test_unique_path_passthrough(self):
        import tempfile

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(fileops.unique_path(tmp, "new.gif"),
                             os.path.join(tmp, "new.gif"))

    def test_adopt_tree_links_images_and_copies_the_database(self):
        # The first-run migration must not copy gigabytes of stickers, and it must
        # not let the new library write into the OLD database. Both are checked here.
        # 首次运行迁移不得复制数 GB 的表情图片，也不得让新库写进"旧"数据库。两者在此
        # 检查。
        import tempfile

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "legacy")
            target = os.path.join(tmp, "current")
            os.makedirs(os.path.join(source, "emojis", "Group"))
            db_path = os.path.join(source, "emoji.db")
            with open(db_path, "wb") as handle:
                handle.write(b"legacy-database")
            image_path = os.path.join(source, "emojis", "Group", "a.gif")
            with open(image_path, "wb") as handle:
                handle.write(b"GIF89a" + b"\x00" * 20)

            counts = fileops.adopt_tree(source, target)
            self.assertEqual(counts["files"], 2)
            self.assertEqual(counts["failed"], 0)

            calls = []
            second = fileops.adopt_tree(source, os.path.join(tmp, "again"),
                                        progress=lambda done, total: calls.append(
                                            (done, total)))
            self.assertEqual(second["failed"], 0)
            self.assertTrue(calls, "the progress callback was never invoked")
            # The last report must settle at 100%, or a progress bar would hang
            # one file short.
            # 最后一次报告必须停在 100%，否则进度条会差一个文件停住。
            self.assertEqual(calls[0], (0, 2))
            self.assertEqual(calls[-1], (2, 2))

            copied_db = os.path.join(target, "emoji.db")
            self.assertTrue(os.path.isfile(copied_db))
            # The database is a real copy: writing it must not touch the source.
            # 数据库是真正的副本：写它不得影响源文件。
            with open(copied_db, "ab") as handle:
                handle.write(b"-new")
            with open(db_path, "rb") as handle:
                self.assertEqual(handle.read(), b"legacy-database")

            copied_image = os.path.join(target, "emojis", "Group", "a.gif")
            self.assertTrue(os.path.isfile(copied_image))
            hardlinked = False
            try:
                hardlinked = os.path.samefile(image_path, copied_image)
            except OSError:
                hardlinked = False
            if hardlinked:
                # Deleting the new path must leave the old library intact.
                # 删掉新路径不得破坏旧库。
                os.remove(copied_image)
                self.assertTrue(os.path.isfile(image_path))

            # A second run is idempotent and must not overwrite what exists.
            # 第二次运行是幂等的，且不得覆盖已存在的内容。
            again = fileops.adopt_tree(source, target)
            self.assertEqual(again["failed"], 0)
            with open(copied_db, "rb") as handle:
                self.assertTrue(handle.read().endswith(b"-new"))

    def test_adopt_tree_falls_back_to_copying(self):
        import tempfile
        from unittest import mock

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "legacy")
            target = os.path.join(tmp, "current")
            os.makedirs(os.path.join(source, "emojis"))
            image_path = os.path.join(source, "emojis", "b.gif")
            with open(image_path, "wb") as handle:
                handle.write(b"GIF89a" + b"\x00" * 4)

            def no_links(*_args, **_kwargs):
                raise OSError("hard links are not supported here")

            with mock.patch.object(fileops.os, "link", no_links):
                counts = fileops.adopt_tree(source, target)
            self.assertEqual(counts["copied"], 1)
            copied = os.path.join(target, "emojis", "b.gif")
            self.assertTrue(os.path.isfile(copied))
            with open(copied, "rb") as handle:
                self.assertTrue(handle.read().startswith(b"GIF89a"))

    def test_copy_upgrades_gif87a_header(self):
        import tempfile

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "old.gif")
            dst = os.path.join(tmp, "new.gif")
            with open(src, "wb") as handle:
                handle.write(b"GIF87a" + b"\x00" * 20)
            self.assertTrue(fileops.copy_upgrading_gif(src, dst))
            with open(dst, "rb") as handle:
                self.assertEqual(handle.read(6), b"GIF89a")
            # Only the header changes / 只改写文件头
            self.assertEqual(os.path.getsize(src), os.path.getsize(dst))

    def test_copy_preserves_gif89a(self):
        import tempfile

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "a.gif")
            dst = os.path.join(tmp, "b.gif")
            with open(src, "wb") as handle:
                handle.write(b"GIF89a" + b"\x11" * 10)
            fileops.copy_upgrading_gif(src, dst)
            # `Path.read_bytes()` rather than a bare `open(...).read()`. The bare form leaves the
            # file object
            # to the garbage collector, and CPython reports it as
            #     ResourceWarning: unclosed file <_io.BufferedReader name='.../b.gif'>
            # which puts two warnings in the CI log on every run. A test that leaks handles is also
            # a poor
            # example in a project whose point is careful resource handling.
            # 用 `Path.read_bytes()` 而不是裸的 `open(...).read()`。后者把文件对象交给垃圾回收，CPython 会报
            #     ResourceWarning: unclosed file <_io.BufferedReader name='.../b.gif'>
            # 每跑一次就在 CI 日志里留两条警告。一个泄漏句柄的测试，在一个以谨慎处理资源为宗旨的项目里也是
            # 坏示范。
            self.assertEqual(pathlib.Path(dst).read_bytes(),
                             pathlib.Path(src).read_bytes())

    def test_remove_dir_retry(self):
        import tempfile

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "tree", "nested")
            os.makedirs(target)
            open(os.path.join(target, "f.txt"), "w").close()
            self.assertTrue(fileops.remove_dir_retry(os.path.join(tmp, "tree")))
            self.assertFalse(os.path.isdir(os.path.join(tmp, "tree")))

    def test_remove_dir_retry_on_missing_is_true(self):
        import tempfile

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(
                fileops.remove_dir_retry(os.path.join(tmp, "absent")))

    def test_rename_dir(self):
        import tempfile

        from gifmanager.core import fileops

        with tempfile.TemporaryDirectory() as tmp:
            old = os.path.join(tmp, "old")
            new = os.path.join(tmp, "new")
            os.makedirs(old)
            open(os.path.join(old, "f.txt"), "w").close()
            self.assertTrue(fileops.rename_dir(old, new))
            self.assertTrue(os.path.isfile(os.path.join(new, "f.txt")))
            self.assertFalse(os.path.isdir(old))

    def test_retry_policy_is_per_platform(self):
        from gifmanager.core import fileops

        tries, delay = fileops.retry_policy()
        self.assertGreaterEqual(tries, 1)
        self.assertGreaterEqual(delay, 0.0)


class ImagingSignatureTests(unittest.TestCase):
    def test_content_kind_by_magic_bytes(self):
        import tempfile

        from gifmanager.core.imaging import signatures

        cases = (
            (b"GIF89a" + b"\x00" * 8, ".jpg", signatures.KIND_GIF),
            (b"\x89PNG\r\n\x1a\n" + b"\x00" * 4, ".txt", signatures.KIND_PNG),
            (b"\xff\xd8\xff\xe0" + b"\x00" * 8, ".png", signatures.KIND_JPEG),
            (b"RIFF\x00\x00\x00\x00WEBP", ".bmp", signatures.KIND_WEBP),
        )
        with tempfile.TemporaryDirectory() as tmp:
            for payload, extension, expected in cases:
                path = os.path.join(tmp, "probe" + extension)
                with open(path, "wb") as handle:
                    handle.write(payload)
                self.assertEqual(signatures.content_kind(path), expected,
                                 extension)

    def test_content_kind_falls_back_to_extension(self):
        import tempfile

        from gifmanager.core.imaging import signatures

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "unknown.gif")
            with open(path, "wb") as handle:
                handle.write(b"\x00" * 16)
            self.assertEqual(signatures.content_kind(path), signatures.KIND_GIF)

    def test_content_kind_missing_file(self):
        from gifmanager.core.imaging import signatures

        self.assertIsNone(signatures.content_kind("does-not-exist.bin"))

    def test_importable_extensions(self):
        from gifmanager.core.imaging import signatures

        self.assertTrue(signatures.is_importable("a.gif"))
        self.assertTrue(signatures.is_importable("a.JPEG"))
        self.assertFalse(signatures.is_importable("a.txt"))
        self.assertTrue(signatures.needs_conversion("a.png"))
        self.assertFalse(signatures.needs_conversion("a.gif"))

    def test_needs_gif_conversion_uses_content_not_extension(self):
        import tempfile

        from gifmanager.core.imaging import signatures

        with tempfile.TemporaryDirectory() as tmp:
            # GIF content under a .jpg name is already a GIF /
            # 伪装 .jpg 的 GIF 内容本身就是 GIF
            path = os.path.join(tmp, "fake.jpg")
            with open(path, "wb") as handle:
                handle.write(b"GIF89a" + b"\x00" * 8)
            self.assertFalse(signatures.needs_gif_conversion(path))
            # PNG content under a .gif name still needs conversion /
            # 伪装 .gif 的 PNG 内容仍需转换
            other = os.path.join(tmp, "fake.gif")
            with open(other, "wb") as handle:
                handle.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 4)
            self.assertTrue(signatures.needs_gif_conversion(other))

    def test_has_gif_signature(self):
        import tempfile

        from gifmanager.core.imaging import signatures

        with tempfile.TemporaryDirectory() as tmp:
            good = os.path.join(tmp, "a.gif")
            with open(good, "wb") as handle:
                handle.write(b"GIF89a")
            self.assertTrue(signatures.has_gif_signature(good))
            self.assertFalse(signatures.has_gif_signature("missing.gif"))

    def test_is_mjpeg_detects_two_scans(self):
        import tempfile

        from gifmanager.core.imaging import signatures

        # SOI, SOS with a 2-byte header, entropy, then a second SOI /
        # SOI、SOS（2 字节头）、熵数据，随后第二个 SOI
        single = b"\xff\xd8" + b"\xff\xda\x00\x02" + b"\x00" * 4 + b"\xff\xd9"
        double = (b"\xff\xd8" + b"\xff\xda\x00\x02" + b"\x00" * 4
                  + b"\xff\xd8" + b"\xff\xd9")
        with tempfile.TemporaryDirectory() as tmp:
            one = os.path.join(tmp, "one.jpg")
            two = os.path.join(tmp, "two.jpg")
            with open(one, "wb") as handle:
                handle.write(single)
            with open(two, "wb") as handle:
                handle.write(double)
            self.assertFalse(signatures.is_mjpeg(one))
            self.assertTrue(signatures.is_mjpeg(two))

    def test_dimensions_from_probe_when_pillow_absent(self):
        from gifmanager.core.imaging import signatures

        # The probe callback stands in for an ffmpeg invocation, so this passes
        # with or without Pillow installed — it only exercises the fallback when
        # Pillow cannot read the file, which is the case for a nonexistent path.
        # 探测回调代替一次 ffmpeg 调用，因此本测试有无 Pillow 都能通过——只在 Pillow
        # 无法读取文件（路径不存在即如此）时演练兜底路径。
        result = signatures.image_dimensions(
            "missing-input.png",
            probe=lambda _p: "Stream #0:0: Video: png, 640x480, 25 fps")
        self.assertEqual(result, (640, 480))

    def test_dimensions_none_without_probe(self):
        from gifmanager.core.imaging import signatures

        self.assertIsNone(signatures.image_dimensions("missing-input.png"))


class LangTests(unittest.TestCase):
    def test_fallback_dictionary(self):
        from gifmanager.core.lang import LanguageManager

        manager = LanguageManager()
        # A key present in the shipped files resolves in either language /
        # 随包文件中存在的键在任何语言下都能解析
        self.assertNotEqual(manager.t("settings"), "settings")
        # An unknown key shows itself rather than raising /
        # 未知键显示键名本身而不是抛异常
        self.assertEqual(manager.t("definitely_missing_key"),
                         "definitely_missing_key")

    def test_format_failure_is_not_fatal(self):
        from gifmanager.core.lang import LanguageManager

        manager = LanguageManager()
        # A placeholder the string does not have must not raise /
        # 字符串中不存在的占位符不得抛异常
        self.assertIsInstance(manager.t("settings", unknown="x"), str)

    def test_available_languages(self):
        from gifmanager.core.lang import LanguageManager

        available = LanguageManager().available_languages()
        self.assertIn("zh_CN", available)
        self.assertIn("en_US", available)

    def test_switch_language(self):
        from gifmanager.core.lang import LanguageManager

        manager = LanguageManager()
        english = manager.t("settings")
        manager.set_language("en_US")
        self.assertEqual(manager.current_lang, "en_US")
        self.assertIsInstance(manager.t("settings"), str)
        self.assertIsInstance(english, str)


class PathTests(unittest.TestCase):
    def test_env_override_wins(self):
        from gifmanager.core import paths

        original = os.environ.get(paths.DATA_DIR_ENV)
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            os.environ[paths.DATA_DIR_ENV] = tmp
            try:
                self.assertEqual(os.path.normcase(paths.data_dir()),
                                 os.path.normcase(tmp))
            finally:
                if original is None:
                    os.environ.pop(paths.DATA_DIR_ENV, None)
                else:
                    os.environ[paths.DATA_DIR_ENV] = original

    def test_resource_directories_exist(self):
        from gifmanager.core import paths

        self.assertTrue(os.path.isdir(paths.resources_dir()))
        self.assertTrue(os.path.isdir(paths.language_dir()))

    def test_database_and_emoji_paths_are_under_the_data_dir(self):
        from gifmanager.core import paths

        base = os.path.join(os.sep, "tmp", "gm-base")
        self.assertEqual(os.path.dirname(paths.database_path(base)), base)
        self.assertEqual(os.path.dirname(paths.emojis_dir(base)), base)


class LegacyMigrationTests(unittest.TestCase):
    # The 1.0.6 -> 2.0 conversions. These are the paths an upgrading user walks,
    # and each of them failed silently before it was written.
    # 1.0.6 -> 2.0 的转换。这些是升级用户会走的路径，而其中每一条在被写出之前都是静默失败的。

    def test_release_tag_parses_through_prefixes(self):
        from gifmanager.core import version

        self.assertEqual(version.parse_tag_version("Update-v1.0.6"), (1, 0, 6))
        self.assertEqual(version.parse_tag_version("v2.0.0"), (2, 0, 0))
        self.assertEqual(version.parse_tag_version("release-2.1.0"), (2, 1, 0))
        self.assertIsNone(version.parse_tag_version("nightly"))
        self.assertIsNone(version.parse_tag_version(None))

    def test_legacy_percentages_become_fractions(self):
        from gifmanager.core import settings

        mapped = settings.from_legacy({"card_scale": "150", "hover_zoom": "130",
                                       "theme": "light", "send_mode": "1"})
        self.assertAlmostEqual(mapped["card_scale"], 1.5)
        self.assertAlmostEqual(mapped["hover_zoom"], 1.3)
        self.assertEqual(mapped["theme"], "light")
        self.assertEqual(mapped["send_mode"], "1")
        applied = settings.from_mapping(mapped)
        self.assertAlmostEqual(applied.card_scale, 1.5)
        self.assertAlmostEqual(applied.hover_zoom, 1.3)
        self.assertEqual(applied.send_mode, settings.SEND_MODE_IMAGE)

    def test_legacy_skips_empty_and_unknown_values(self):
        from gifmanager.core import settings

        mapped = settings.from_legacy({"theme": "", "not_a_setting": "x",
                                       "language": None})
        self.assertEqual(mapped, {})

    def test_legacy_hotkey_is_taken_from_the_injected_storage(self):
        from gifmanager.core import settings

        mapped = settings.from_legacy(
            {"theme": "dark"},
            hotkey_storage={"modifiers": 3, "key": "F9"})
        self.assertEqual(mapped["hotkey"], {"modifiers": 3, "key": "F9"})


class BuiltinNameTests(unittest.TestCase):
    def test_a_seeded_name_is_recognised_across_releases(self):
        from gifmanager.core.store import schema

        self.assertTrue(schema.builtin_name_is_default("全部", schema.ROLE_ALL))
        self.assertTrue(schema.builtin_name_is_default("All", schema.ROLE_ALL))
        self.assertTrue(schema.builtin_name_is_default("默认", schema.ROLE_DEFAULT))
        self.assertTrue(schema.builtin_name_is_default("默认表情",
                                                       schema.ROLE_DEFAULT))
        self.assertTrue(schema.builtin_name_is_default("Default Expression",
                                                       schema.ROLE_DEFAULT))

    def test_a_renamed_builtin_is_not_treated_as_a_default(self):
        from gifmanager.core.store import schema

        self.assertFalse(schema.builtin_name_is_default("我的全部", schema.ROLE_ALL))
        self.assertFalse(schema.builtin_name_is_default("", schema.ROLE_ALL))


class UpdateReleaseTests(unittest.TestCase):
    # The GitHub fallback, exercised with synthetic payloads: no network.
    # GitHub 回退，用合成载荷演练：不联网。

    def _payload(self):
        return {
            "tag_name": "Update-v9.9.9",
            "body": "notes",
            "published_at": "2026-01-02T03:04:05Z",
            "assets": [
                {"name": "GIFManager-9.9.9-linux-x86_64.AppImage",
                 "browser_download_url": "https://example.invalid/app.AppImage",
                 "size": 100, "digest": "sha256:" + "a" * 64},
                {"name": "GIFManager-Setup-9.9.9.exe",
                 "browser_download_url": "https://example.invalid/setup.exe",
                 "size": 200, "digest": "sha256:" + "b" * 64},
            ],
        }

    def test_asset_is_chosen_for_the_platform(self):
        from gifmanager.core import updater

        windows = updater.choose_asset(self._payload()["assets"], "windows")
        self.assertTrue(windows["name"].endswith(".exe"))
        linux = updater.choose_asset(self._payload()["assets"], "linux")
        self.assertTrue(linux["name"].endswith(".AppImage"))
        self.assertIsNone(updater.choose_asset(self._payload()["assets"], "macos"))

    def test_release_becomes_a_manifest_shaped_description(self):
        from gifmanager.core import updater

        parsed = updater.release_from_github(self._payload(), "windows")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["version"], "9.9.9")
        self.assertEqual(parsed["url"], "https://example.invalid/setup.exe")
        self.assertEqual(parsed["size"], 200)
        self.assertEqual(parsed["sha256"], "b" * 64)
        self.assertEqual(parsed["notes"], "notes")

    def test_a_release_with_no_installable_asset_is_refused(self):
        from gifmanager.core import updater

        payload = {"tag_name": "v9.9.9", "assets": []}
        self.assertIsNone(updater.release_from_github(payload, "windows"))

    def test_an_unverifiable_download_is_refused_before_the_transfer(self):
        from gifmanager.core import updater

        result = updater.download("http://127.0.0.1:9/never", "unused.bin")
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], updater.STATE_INVALID)


class LogRotationTests(unittest.TestCase):
    # Per-session log files accumulate; pruning must keep the newest and remove the
    # rest, without ever deleting the file of the session that is starting.
    # 每次会话一个日志文件会不断累积；修剪必须保留最新的、删掉其余的，并且绝不删除正在
    # 启动的这次会话的文件。

    def _make_logs(self, directory, count, age_days):
        import time

        now = time.time()
        paths = []
        for index in range(count):
            path = os.path.join(directory, f"202601{index:02d}_000000.log")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("x")
            stamp = now - age_days * 86400 - index
            os.utime(path, (stamp, stamp))
            paths.append(path)
        return paths, now

    def test_prune_keeps_the_newest_files(self):
        import tempfile

        from gifmanager.core import logging_setup

        with tempfile.TemporaryDirectory() as tmp:
            paths, now = self._make_logs(tmp, 5, age_days=1)
            removed = logging_setup.prune_logs(tmp, keep=2, max_age_days=30,
                                               now=now)
            self.assertEqual(removed, 3)
            remaining = sorted(name for name in os.listdir(tmp)
                               if name.endswith(".log"))
            self.assertEqual(len(remaining), 2)
            self.assertIn(os.path.basename(paths[0]), remaining)

    def test_prune_never_deletes_the_only_file(self):
        import tempfile

        from gifmanager.core import logging_setup

        with tempfile.TemporaryDirectory() as tmp:
            # A restored backup or a clock change can leave one very old file; it is
            # still this session's predecessors and the newest file present.
            # 恢复备份或时钟变更可能留下一个很旧的文件；它仍是本次会话的前代，也是现有
            # 最新的文件。
            _paths, now = self._make_logs(tmp, 1, age_days=100)
            removed = logging_setup.prune_logs(tmp, keep=30, max_age_days=30,
                                               now=now)
            self.assertEqual(removed, 0)
            self.assertEqual(len(os.listdir(tmp)), 1)

    def test_prune_drops_expired_files_beyond_the_keep_window(self):
        import tempfile

        from gifmanager.core import logging_setup

        with tempfile.TemporaryDirectory() as tmp:
            _paths, now = self._make_logs(tmp, 3, age_days=100)
            removed = logging_setup.prune_logs(tmp, keep=30, max_age_days=30,
                                               now=now)
            self.assertEqual(removed, 2)
            self.assertEqual(len(os.listdir(tmp)), 1)


class UpdateManifestTests(unittest.TestCase):
    # The manifest now carries one entry per platform, and the download verifies an
    # optional MD5 as well as the SHA-256. Both are what make a release published by
    # CI verifiable without a signature.
    # 清单现在按平台携带条目，下载除 SHA-256 外还校验可选的 MD5。两者共同使 CI 发布的版本
    # 在无签名的情况下仍可校验。

    def test_platform_entry_is_selected(self):
        from gifmanager.core import updater

        payload = {"version": "2.0.0", "assets": {
            "windows": {"url": "https://example/win.exe", "sha256": "a" * 64,
                        "size": 10},
            "linux": {"url": "https://example/linux.AppImage",
                      "sha256": "b" * 64, "size": 20},
        }}
        parsed = updater.parse_manifest(payload, "linux")
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["url"], "https://example/linux.AppImage")
        self.assertEqual(parsed["size"], 20)
        missing = updater.parse_manifest(payload, "macos")
        self.assertFalse(missing["ok"])

    def test_download_without_any_check_is_refused(self):
        from gifmanager.core import updater

        result = updater.download("file:///does-not-matter", "/tmp/none")
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], updater.STATE_INVALID)

    def test_download_verifies_md5(self):
        import hashlib
        import pathlib
        import tempfile

        from gifmanager.core import updater

        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "payload.bin")
            with open(source, "wb") as handle:
                handle.write(b"payload")
            target = os.path.join(tmp, "out.bin")
            url = pathlib.Path(source).as_uri()
            good = updater.download(
                url, target,
                expected_md5=hashlib.md5(b"payload").hexdigest())
            self.assertTrue(good["ok"], good)
            self.assertEqual(good["md5"],
                             hashlib.md5(b"payload").hexdigest())
            bad = updater.download(url, target, expected_md5="0" * 32)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["state"], updater.STATE_CORRUPT)

    def test_manifest_builder_hashes_installers(self):
        import hashlib
        import importlib.util
        import pathlib
        import tempfile

        tool = (pathlib.Path(__file__).resolve().parents[2] / "tools"
                / "make_update_manifest.py")
        spec = importlib.util.spec_from_file_location("manifest_tool", str(tool))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with tempfile.TemporaryDirectory() as tmp:
            windows = os.path.join(tmp, "GIFManager-Setup-2.0.0.exe")
            linux = os.path.join(tmp, "GIFManager-2.0.0-linux-x86_64.AppImage")
            with open(windows, "wb") as handle:
                handle.write(b"win")
            with open(linux, "wb") as handle:
                handle.write(b"linux")
            manifest = module.build_manifest(
                [windows, linux], "2.0.0", "LwoSnow/GIFManager",
                published="2026-01-01")
            self.assertEqual(manifest["version"], "2.0.0")
            self.assertIn("windows", manifest["assets"])
            self.assertIn("linux", manifest["assets"])
            entry = manifest["assets"]["windows"]
            self.assertEqual(entry["sha256"], hashlib.sha256(b"win").hexdigest())
            self.assertEqual(entry["md5"], hashlib.md5(b"win").hexdigest())
            self.assertEqual(entry["size"], 3)
            self.assertEqual(entry["version"], "2.0.0")
            self.assertEqual(entry["platform"], "windows")
            self.assertIn("/releases/download/v2.0.0/", entry["url"])

    def test_signature_verifies_and_tampering_fails(self):
        import base64
        import tempfile
        from unittest import mock

        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )

        from gifmanager.core import updater

        private = Ed25519PrivateKey.generate()
        public_pem = private.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo)
        with tempfile.TemporaryDirectory() as tmp:
            key_path = os.path.join(tmp, "public.pem")
            with open(key_path, "wb") as handle:
                handle.write(public_pem)
            entry = {"url": "https://example/app.exe", "sha256": "a" * 64,
                     "md5": "b" * 32, "size": 3,
                     "version": "2.0.0", "platform": "windows"}
            signature = base64.b64encode(
                private.sign(updater.canonical_asset_payload(entry))).decode()
            with mock.patch.object(updater, "public_key_path",
                                   return_value=key_path):
                self.assertTrue(updater.verify_asset_signature(entry, signature))
                tampered = dict(entry, size=4)
                self.assertFalse(
                    updater.verify_asset_signature(tampered, signature))
                manifest = {"version": "2.0.0",
                            "assets": {"windows": dict(entry,
                                                       signature=signature)}}
                parsed = updater.parse_manifest(manifest, "windows")
                self.assertTrue(parsed["signatureValid"])
                parsed_bad = updater.parse_manifest(
                    {"version": "2.0.0",
                     "assets": {"windows": dict(tampered,
                                                signature=signature)}},
                    "windows")
                self.assertFalse(parsed_bad["signatureValid"])
                # A valid signature must not be replayable under a downgraded
                # version: version is part of the signed payload.
                # 合法签名不得在降级版本下重放：版本属于签名载荷。
                replay = updater.parse_manifest(
                    {"version": "1.0.0",
                     "assets": {"windows": dict(
                         {k: v for k, v in entry.items()
                          if k not in ("version", "platform")},
                         signature=signature)}},
                    "windows")
                self.assertFalse(replay["signatureValid"])


class AnimationConversionTests(unittest.TestCase):
    # Animated conversion must NOT depend on ffmpeg: Pillow keeps every frame for
    # animated WebP/APNG, and MJPEG is split by marker scanning.
    # 动画转换不得依赖 ffmpeg：Pillow 为动画 WebP/APNG 保留全部帧，MJPEG 则由标记扫描拆分。

    def _converter(self):
        from gifmanager.core.imaging.converter import MediaConverter

        return MediaConverter(ffmpeg_enabled=False, max_dim=512)

    @staticmethod
    def _frames(path):
        from PIL import Image

        with Image.open(path) as image:
            return int(getattr(image, "n_frames", 1))

    def test_animated_webp_keeps_frames_without_ffmpeg(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "anim.webp")
            dst = os.path.join(tmp, "anim.gif")
            frames = [Image.new("RGB", (32, 32), colour)
                      for colour in ((200, 30, 30), (30, 200, 30),
                                     (30, 30, 200))]
            frames[0].save(src, "WEBP", save_all=True,
                           append_images=frames[1:], duration=100, loop=0)
            self.assertTrue(self._converter().convert_to_gif(src, dst))
            self.assertEqual(self._frames(dst), 3)

    def test_animated_png_keeps_frames_without_ffmpeg(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "anim.png")
            dst = os.path.join(tmp, "anim.gif")
            frames = [Image.new("RGB", (32, 32), colour)
                      for colour in ((200, 30, 30), (30, 30, 200))]
            frames[0].save(src, "PNG", save_all=True,
                           append_images=frames[1:], duration=100, loop=0)
            self.assertTrue(self._converter().convert_to_gif(src, dst))
            self.assertEqual(self._frames(dst), 2)

    def test_mjpeg_keeps_frames_without_ffmpeg(self):
        from io import BytesIO

        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "movie.jpg")
            dst = os.path.join(tmp, "movie.gif")
            pieces = []
            for colour in ((10, 20, 30), (200, 10, 10)):
                buffer = BytesIO()
                Image.new("RGB", (24, 24), colour).save(buffer, "JPEG")
                pieces.append(buffer.getvalue())
            with open(src, "wb") as handle:
                handle.write(b"".join(pieces))
            self.assertTrue(self._converter().convert_to_gif(src, dst))
            self.assertEqual(self._frames(dst), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
