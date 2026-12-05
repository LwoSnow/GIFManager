"""Verify that a 1.x library can be merged into the current one, without touching the source.

# What is built here

A throwaway 1.x library with the column set a real one has (`emojis` with
`filename`/`text_content`, a
`groups` table with a builtin "All"), one image group, one text group, one image and one text
sticker. Then
the merge runs and the CURRENT store is asked what it got.

# Why both directions are asserted

A merge that imports everything but also rewrites the source folder is not a merge, it is a move
with extra
steps; the old folder has to keep working so a user who dislikes the result can go back. And a
merge that
duplicates on a second run would turn "ask again later" into a way to multiply a library, so the
duplicate
path is checked too.

# 本脚本验证 1.x 素材库能合并进当前库，且不改动来源。

# 这里构造什么

一个一次性的 1.x 素材库，列集与真实版本一致（`emojis` 含 `filename`/`text_content`，`groups` 含内置
"All"）：一个图片分组、一个文字分组、一张图片、一条文字贴纸。随后运行合并，并向"当前"存储询问它得到了
什么。

# 为什么要验证两个方向

一个把所有东西都导入、却顺手改写了来源目录的合并不是合并，而是多绕几步的移动；旧目录必须继续可用，用户
若不喜欢结果还能退回。而"第二次运行会重复导入"的合并，会把"稍后再问"变成让素材库翻倍的手段，因此重复
路径也一并检查。
"""
import os
import sqlite3
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHONUTF8"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The 1.x schema, copied from a real library on disk: column order differs between builds,
# which is exactly
# why the reader looks columns up instead of assuming positions.
# 1.x 的真实 schema，抄自磁盘上的真实素材库：不同构建之间列顺序不同，而这正是读取方按名称查列、不假定位置
# 的原因。
LEGACY_DDL = """
    CREATE TABLE groups (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        type TEXT NOT NULL DEFAULT 'image',
        sort_order INTEGER NOT NULL DEFAULT 0,
        is_builtin INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        builtin_role TEXT DEFAULT ''
    );
    CREATE TABLE emojis (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id INTEGER NOT NULL,
        filename TEXT DEFAULT '',
        text_content TEXT DEFAULT '',
        original_name TEXT DEFAULT '',
        content_hash TEXT DEFAULT '',
        sort_order INTEGER NOT NULL DEFAULT 0,
        col_index INTEGER NOT NULL DEFAULT 0,
        user_sorted INTEGER NOT NULL DEFAULT 0,
        use_count INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        src_hash TEXT DEFAULT ''
    );
"""


def build_legacy_library(root):
    # A minimal but structurally real 1.x library.
    # 一个最小但结构真实的 1.x 素材库。
    from PIL import Image

    emoji_dir = os.path.join(root, "emojis")
    os.makedirs(os.path.join(emoji_dir, "旧表情"), exist_ok=True)
    os.makedirs(os.path.join(emoji_dir, "句子"), exist_ok=True)

    image_path = os.path.join(emoji_dir, "旧表情", "abc123.gif")
    Image.new("RGB", (32, 32), (20, 120, 200)).save(image_path, "GIF")

    database = os.path.join(root, "emoji.db")
    connection = sqlite3.connect(database)
    try:
        connection.executescript(LEGACY_DDL)
        connection.execute(
            "INSERT INTO groups (id, name, type, sort_order, is_builtin, builtin_role)"
            " VALUES (1, 'All', 'image', 0, 1, 'all')")
        connection.execute(
            "INSERT INTO groups (id, name, type, sort_order, is_builtin, builtin_role)"
            " VALUES (2, '旧表情', 'image', 1, 0, '')")
        connection.execute(
            "INSERT INTO groups (id, name, type, sort_order, is_builtin, builtin_role)"
            " VALUES (3, '句子', 'text', 2, 0, '')")
        connection.execute(
            "INSERT INTO emojis (group_id, filename, original_name) VALUES (2, ?, ?)",
            ("abc123.gif", "旧图"))
        connection.execute(
            "INSERT INTO emojis (group_id, text_content) VALUES (3, ?)",
            ("旧版的一句话",))
        connection.commit()
    finally:
        connection.close()
    return database


def main():
    problems = []
    from gifmanager.backend import MemorySettingsStore, create_backend
    from gifmanager.core import legacy_library

    root = tempfile.mkdtemp(prefix="gm-legacy-")
    legacy = os.path.join(root, "legacy")
    os.makedirs(legacy)
    build_legacy_library(legacy)

    # ---- an EMPTY library must still be OFFERED the merge ------------------------------------
    #
    # Automatic adoption only runs while the data directory has no `emoji.db`, and opening the
    # window
    # creates one. A launch that found nothing therefore left the application in a state where
    # adoption
    # never ran again AND (with the old rule) the user was never asked either: an empty grid
    # with a real
    # library one folder away. That is the reported "all my stickers are gone".
    # ---- 空素材库同样必须"被询问" ------------------------------------------------------------
    #
    # 自动接收只在数据目录"没有" `emoji.db` 时运行，而打开窗口就会创建它。因此一次"什么都没找到"的启动会让
    # 应用进入"接收永不再运行"、并且（按旧规则）"从不询问"的状态：空白网格，而真实素材库就在隔壁目录。这正是
    # 被报告的"我的表情包全没了"。
    offer_backend = create_backend(data_dir=tempfile.mkdtemp(prefix="gm-offer-"),
                                   settings_store=MemorySettingsStore(), log=False)
    try:
        if not offer_backend.is_library_empty():
            problems.append("the fresh data directory was not reported empty")
        # Two gates are deliberately bypassed, and only these two: the candidate list (a temp
        # folder is
        # passed explicitly) and `_data_dir_was_explicit` (an explicit data dir suppresses the
        # question so
        # tests and portable runs are never interrupted). What is under test is the
        # EMPTY-library rule.
        # 只绕过两道关卡，且仅此两道：候选列表（临时目录是显式传入的）与 `_data_dir_was_explicit`
        # （显式数据目录会抑制提问，以免打扰测试与便携运行）。被测的是"空素材库"那条规则。
        offer_backend._legacy_library_candidates = lambda: [legacy]
        offer_backend._data_dir_was_explicit = False
        offered = offer_backend.pending_legacy_merge()
        print("offered to an empty library:", offered.get("path"), offered.get("stickers"))
        if not offered:
            problems.append("an empty library was not offered the legacy merge")
        elif offered.get("stickers") != 2:
            problems.append(f"the offer reported {offered.get('stickers')} stickers, expected 2")
        # A refusal must be permanent, or the same question reopens the dialog on every start.
        # 拒绝必须是永久的，否则同一个问题每次启动都会重开对话框。
        offer_backend.dismiss_legacy_merge(legacy)
        if offer_backend.pending_legacy_merge():
            problems.append("a dismissed legacy library was offered again")
    finally:
        offer_backend.close()

    described = legacy_library.describe(legacy)
    print("describe:", described)
    if not described:
        print("LEGACY MERGE CHECK FAILED: the library was not recognised")
        return 1
    if described["groups"] != 2:
        problems.append(f"describe reported {described['groups']} groups, expected 2")
    if described["stickers"] != 2:
        problems.append(f"describe reported {described['stickers']} stickers, expected 2")
    if described["texts"] != 1:
        problems.append(f"describe reported {described['texts']} text stickers, expected 1")

    # The source, before and after: database bytes and the file count must both survive untouched.
    # 来源在合并前后的状态：数据库字节与文件数都必须原样保留。
    source_files_before = sorted(
        os.path.relpath(os.path.join(base, name), legacy)
        for base, _dirs, names in os.walk(legacy) for name in names)
    source_db_mtime = os.path.getmtime(os.path.join(legacy, "emoji.db"))

    backend = create_backend(data_dir=tempfile.mkdtemp(prefix="gm-current-"),
                             settings_store=MemorySettingsStore(), log=False)
    try:
        current = backend.store
        before = current.count_groups()
        summary = legacy_library.merge_into(current, legacy)
        print("summary :", summary)
        print("groups  : before", before, "-> after", current.count_groups())

        if summary["groups"] != 2:
            problems.append(f"merge created {summary['groups']} groups, expected 2")
        if summary["stickers"] != 1:
            problems.append(f"merge imported {summary['stickers']} images, expected 1")
        if summary["texts"] != 1:
            problems.append(f"merge imported {summary['texts']} text stickers, expected 1")
        if summary["failed"] or summary["missing"]:
            problems.append(f"merge reported failures: {summary}")

        merged_group = current.get_group_by_name("旧表情")
        if merged_group is None:
            problems.append("the image group was not created")
            image_count = 0
        else:
            image_count = current.count_emojis_in_group(merged_group["id"])
            if image_count != 1:
                problems.append(
                    f"the merged image group holds {image_count} stickers, expected 1")
        text_group = current.get_group_by_name("句子")
        if text_group is None or text_group["type"] != "text":
            problems.append("the text group was not created with its type")

        # The builtin "All" of the legacy library must NOT become a real group here: it is a
        # view, and
        # materialising it would duplicate every sticker into a folder of its own.
        # 旧库的内置"全部"不得在此变成真实分组：它是视图，实体化会把每张贴纸复制进它自己的文件夹。
        if current.get_group_by_name("All") is not None:
            problems.append("the legacy builtin 'All' was materialised as a real group")

        # ---- idempotence --------------------------------------------------
        # A second run must import nothing new: `import_emoji` reports duplicates by content hash.
        # 第二次运行不得导入任何新东西：`import_emoji` 按内容哈希报告重复。
        first_counts = (current.count_groups(), current.count_all_emojis())
        second = legacy_library.merge_into(current, legacy)
        print("second  :", second)
        if second["stickers"] or second["texts"]:
            problems.append(f"a second merge imported again: {second}")
        if (current.count_groups(), current.count_all_emojis()) != first_counts:
            problems.append("a second merge changed the library")

        # ---- the source is untouched --------------------------------------
        # ---- 来源分毫未动 ------------------------------------------------
        source_files_after = sorted(
            os.path.relpath(os.path.join(base, name), legacy)
            for base, _dirs, names in os.walk(legacy) for name in names)
        if source_files_after != source_files_before:
            problems.append("merging changed the files in the source folder")
        if os.path.getmtime(os.path.join(legacy, "emoji.db")) != source_db_mtime:
            problems.append("merging wrote to the source database")

        print("source files:", len(source_files_after), "(unchanged:",
              source_files_after == source_files_before, ")")
        print("image sample:", image_count)
    finally:
        backend.close()

    print()
    if problems:
        print("LEGACY MERGE CHECK FAILED / 旧库合并检查未通过")
        for problem in problems:
            print("  " + problem)
        return 1
    print("LEGACY MERGE CHECK OK / 旧库合并检查通过")
    print("  a 1.x library is described, merged once, not merged twice, and left untouched")
    print("  1.x 素材库能被描述、只合并一次、不会重复合并，且原目录分毫未动")
    return 0


if __name__ == "__main__":
    import os as _os

    _status = main()
    sys.stdout.flush()
    sys.stderr.flush()
    _os._exit(_status)
