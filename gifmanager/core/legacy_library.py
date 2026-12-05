"""Read a 1.x library and MERGE it into the current one.

# Why a merge rather than a redirect or a dual read

1.x keeps its library at `Documents/GIFManager` (installed) or `<program>/data` (portable); this
release
uses the per-user data directory. When a user upgrades there are three ways to reach the old
stickers, and
only one of them can be maintained:

    * **Point the store at the old folder.** Works only while the two schemas are identical, and
      the new
    application would then WRITE into `Documents` - a user's document tree - and would lose its
    own library
    the moment the old folder is cleaned up.
    * **Read both libraries at once.** Every query, every group, every id would need to answer
      "which library
    is this from". The second source of truth is a permanent tax on every future change.
    * **Merge, once, with consent.** The old folder is read-only here: its rows are copied into
      the current
    store through the normal import path, so hashes, filenames and dedupe behave exactly like
    any other
    import. Afterwards there is one library again, and the old folder is untouched.

This module is the third option. It never writes to the source, and it never deletes anything.

# 为什么是合并，而不是改指向或双库读取

1.x 把素材库放在 `Documents/GIFManager`（安装版）或 `<程序>/data`（便携版）；本发布使用按用户的
数据目录。升级时有三条路可以拿到旧贴纸，而只有一条能长期维护：

  * **把存储指向旧目录**：只在两套 schema 完全相同时可行，而且新应用此后会"写入" `Documents`——用户的
    文档树——并且一旦旧目录被清理，它自己的库也没了。
  * **同时读取两个库**：每次查询、每个分组、每个 id 都要回答"这条来自哪个库"。第二个事实来源会成为
    此后每一次改动的永久税负。
  * **征得同意后合并一次**：此处对旧目录只读：它的行经正常导入路径复制进当前存储，因此哈希、文件名与
    去重都与其他任何导入完全一致。合并后重新只剩一个库，而旧目录分毫未动。

本模块即第三种方案。它从不写入来源，也从不删除任何东西。
"""
import logging
import os
import sqlite3

from gifmanager.core.store import schema
from gifmanager.core.store.emojis import RESULT_DUPLICATE, RESULT_OK

log = logging.getLogger("GIFManager")

# The database file whose presence makes a directory a library. Checked as a FILE, not as a
# directory:
# an `emojis/` folder alone can be the remains of a half-deleted library, and merging that
# would create
# rows pointing at nothing.
# 使一个目录成为素材库的数据库文件。按"文件"检查而非目录：只有 `emojis/` 可能是一个删了一半的素材库的
# 残骸，合并它会造出指向空无的记录。
DATABASE_NAME = "emoji.db"

# Emoji files live under `<library>/emojis/<group name>/<filename>` in both releases. Named
# here because
# the merge resolves every source file through it, and one wrong join is a silent "file missing".
# 两个版本的表情文件都在 `<库>/emojis/<分组名>/<文件名>` 下。在此命名，因为合并要经它解析每个源文件，
# 而拼错一处就是静默的"文件缺失"。
EMOJI_DIR_NAME = "emojis"


def looks_like_library(directory):
    # True when `directory` contains a library database. Cheap and read-only.
    # 目录中含数据库时为 True。廉价且只读。
    try:
        return os.path.isfile(os.path.join(str(directory), DATABASE_NAME))
    except OSError:
        return False


def _is_all_view(name, role):
    # True only for the "All" pseudo-group.
    #
    # `builtin_role` is the authoritative field: `'all'` is the view, `'default'` is a REAL
    # group that
    # happens to be builtin - 1.x sets `is_builtin` on both. When the older builds have no role
    # column, the
    # name is the only signal left, and it is matched case-insensitively against the legacies'
    # literal "All".
    # 仅对"全部"伪分组为 True。
    #
    # `builtin_role` 才是权威字段：`'all'` 是视图，`'default'` 是"恰好内置"的真实分组——1.x 给两者都置了
    # `is_builtin`。更旧的构建没有 role 列时，名称是唯一线索，因此与旧版字面量 "All" 做大小写不敏感匹配。
    role = (str(role or "")).strip().lower()
    if role:
        return role == "all"
    return str(name or "").strip().lower() == "all"


def _connect(directory):
    # A READ-ONLY connection to the legacy database.
    #
    # The store class is deliberately not reused: constructing it runs schema MIGRATIONS, and a
    # migration
    # against the user's old library would rewrite it - the one thing a merge must never do.
    # Plain sqlite3
    # with `mode=ro` cannot write even by accident.
    # 对旧数据库的"只读"连接。
    #
    # 刻意不复用 Store 类：构造它就会执行 schema 迁移，而对用户旧库执行迁移会重写它——这正是合并绝不可做
    # 的事。使用带 `mode=ro` 的裸 sqlite3，连意外写入都不可能。
    path = os.path.join(str(directory), DATABASE_NAME)
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _columns(connection, table):
    # Column names of `table`, or an empty set when it does not exist. Used to tolerate the small
    # differences between 1.x builds instead of assuming one exact schema.
    # `table` 的列名，表不存在时为空集。用于容忍 1.x 各版本之间的细微差异，而不是假定某个精确 schema。
    try:
        return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def describe(directory):
    # What the merge would bring, without changing anything: counts per kind, plus the file
    # count that
    # would be inspected. Returns None when the directory is not a library.
    #
    # This is what the prompt shows. A merge request that cannot say "626 stickers in 3 groups"
    # is asking
    # the user to approve an unknown quantity.
    # 合集会带来什么，且不改动任何东西：每类计数，以及将被检查的文件数。目录不是素材库时返回 None。
    #
    # 这正是提示框显示的内容。一个说不出"3 个分组里的 626 张贴纸"的合并请求，是在要求用户批准未知数量。
    if not looks_like_library(directory):
        return None
    try:
        connection = _connect(directory)
    except sqlite3.Error:
        log.exception("legacy: cannot open %s read-only", directory)
        return None
    try:
        columns = _columns(connection, "emojis")
        if not columns:
            return None
        has_text = "text_content" in columns
        try:
            stickers = int(connection.execute("SELECT COUNT(*) FROM emojis").fetchone()[0])
            if has_text:
                texts = int(connection.execute(
                    "SELECT COUNT(*) FROM emojis"
                    " WHERE text_content IS NOT NULL AND text_content <> ''").fetchone()[0])
            else:
                texts = 0
        except sqlite3.Error:
            log.exception("legacy: cannot count the rows in %s", directory)
            return None
        groups = 0
        group_columns = _columns(connection, "groups")
        if group_columns:
            try:
                role_column = ("builtin_role" if "builtin_role" in group_columns else "''")
                for _id, name, role in connection.execute(
                        f"SELECT id, name, {role_column} FROM groups ORDER BY id"):
                    if not _is_all_view(name, role):
                        groups += 1
            except sqlite3.Error:
                groups = 0
        return {
            "path": os.path.abspath(str(directory)),
            "groups": groups,
            "stickers": stickers,
            "texts": texts,
            "images": max(0, stickers - texts),
        }
    finally:
        connection.close()


def _unique_group_name(store, name, grp_type):
    # A group name that is free in the CURRENT library, or the id of an existing group of the
    # same type.
    #
    # Returns `(group_id, created)`. A same-named group of the SAME type is
    # reused, so merging is not a way to grow a duplicate default group.
    # A same-named group of the OTHER type cannot be reused (the store would refuse the
    # move), so a numbered suffix is used instead of silently dropping the stickers.
    # way
    # to grow a duplicate default group every time. A same-named group of the OTHER type cannot be
    # reused (the store would refuse the move), so a numbered suffix is used instead of silently
    # dropping the stickers.
    # 在当前素材库中可用的分组名，或同类型同名分组的 id。
    #
    # 返回 `(group_id, created)`。同名且"同类型"的分组被复用，因此合并不会每次多长一个"默认"；同名但
    # "不同类型"的分组无法复用（存储会拒绝这种移动），于是使用带编号的后缀，而不是静默丢下那些贴纸。
    existing = store.get_group_by_name(name)
    if existing is not None:
        if existing["type"] == grp_type:
            return int(existing["id"]), False
        base = name
        index = 2
        while store.get_group_by_name(f"{base} ({index})") is not None:
            index += 1
        name = f"{base} ({index})"
    return int(store.create_group(name, grp_type)), True


def merge_into(store, directory, progress=None):
    # Copy a 1.x library's groups and stickers INTO `store`.
    #
    # # What is copied, and through which door
    #
    # Images go through `store.import_emoji(...)`, not by inserting rows directly: that path
    # computes the
    # content hash, picks the stored filename, converts if asked and refuses duplicates inside
    # the target
    # group. So a merge has the same guarantees as importing the same files by hand, and
    # running it twice
    # adds nothing the second time (`RESULT_DUPLICATE`).
    #
    # Text stickers go through `add_text_emoji`, which owns the limits and the ordering.
    #
    # Builtin groups are skipped: "All" is a view, not a place, and the current library already
    # has one.
    #
    # # What is NOT copied
    #
    # Usage counts, manual sort order and per-card geometry. They are 1.x session facts tied to that
    # library's ids; inventing them here would put stickers in an order the user never chose.
    # 把 1.x 素材库的分组与贴纸"复制进" `store`。
    #
    # # 复制什么，以及走哪扇门
    #
    # 图片经 `store.import_emoji(...)`，而不是直接插行：那条路径会计算内容哈希、决定存储文件名、按需转换，
    # 并在目标分组内拒绝重复。因此合并与手工导入同一批文件有相同的保证，而运行两次第二次不会多出任何东西
    # （`RESULT_DUPLICATE`）。
    #
    # 文字贴纸经 `add_text_emoji`，长度限制与排序由它负责。
    #
    # 内置分组被跳过："全部"是视图而非存放地，且当前素材库已经有一个。
    #
    # # 不复制什么
    #
    # 使用次数、手工排序、每张卡片的几何。它们是绑定在该库 id 上的 1.x 会话事实；在此凭空生成只会让贴纸
    # 落在用户从未选择过的顺序里。
    summary = {
        "path": os.path.abspath(str(directory)),
        "groups": 0,
        "stickers": 0,
        "texts": 0,
        "duplicates": 0,
        "missing": 0,
        "failed": 0,
    }
    if not looks_like_library(directory):
        return summary
    try:
        connection = _connect(directory)
    except sqlite3.Error:
        log.exception("legacy: cannot open %s for merging", directory)
        return summary
    try:
        emoji_columns = _columns(connection, "emojis")
        if not emoji_columns:
            return summary
        group_columns = _columns(connection, "groups")
        text_column = "text_content" if "text_content" in emoji_columns else "''"
        filename_column = "filename" if "filename" in emoji_columns else "''"
        name_column = "original_name" if "original_name" in emoji_columns else "''"

        # ---- groups -------------------------------------------------------
        # Map every legacy group id to a group in this library.
        # 把每个旧分组 id 映射到本库中的一个分组。
        id_map = {}
        legacy_groups = []
        if group_columns:
            builtin = "is_builtin" if "is_builtin" in group_columns else "0"
            role_column = "builtin_role" if "builtin_role" in group_columns else "''"
            type_column = "type" if "type" in group_columns else "'image'"
            for row in connection.execute(
                    f"SELECT id, name, {type_column}, {role_column} FROM groups ORDER BY id"):
                legacy_groups.append({"id": row[0], "name": row[1], "type": row[2],
                                      "role": row[3]})
        all_id = store._all_group_id()
        default_id = store.default_group_id()
        for legacy in legacy_groups:
            if _is_all_view(legacy["name"], legacy["role"]):
                # ONLY the "All" view is skipped. It is a view, not a place, and its legacy name is
                # localised ("All"); materialising it would create a folder that duplicates
                # every sticker.
                #
                # `is_builtin` alone is NOT the test: a real 1.x library sets it on the DEFAULT
                # group too
                # (role "default", 469 stickers in the measured one), so keying off it silently
                # dropped
                # every sticker of the largest group.
                # 只有"全部"视图被跳过。它是视图而非存放地，且其旧名是本地化的（"All"）；把它实体化会造出
                # 一个复制了每张贴纸的文件夹。
                #
                # 单看 `is_builtin` 不是判据：真实 1.x 素材库把"默认"分组也标成内置（role 为 "default"，
                # 实测那个分组有 469 张贴纸），以它为判据会静默丢掉最大分组的每一张贴纸。
                id_map[legacy["id"]] = default_id
                continue
            grp_type = legacy["type"] if legacy["type"] in (
                schema.TYPE_IMAGE, schema.TYPE_TEXT) else schema.TYPE_IMAGE
            group_id, created = _unique_group_name(store, legacy["name"], grp_type)
            id_map[legacy["id"]] = group_id
            if created:
                summary["groups"] += 1

        # ---- stickers -----------------------------------------------------
        # ---- 贴纸 ---------------------------------------------------------
        existing_texts = {}
        for target_group, rows_of_group in (
                (group_id, store.get_emojis_by_group(group_id))
                for group_id in set(id_map.values()) if group_id is not None):
            texts = {str(row["text_content"]) for row in rows_of_group
                     if (row["text_content"] or "") != ""}
            if texts:
                existing_texts[target_group] = texts
        rows = connection.execute(
            f"SELECT id, group_id, {filename_column}, {text_column}, {name_column} "
            f"FROM emojis ORDER BY id").fetchall()
        total = len(rows)
        for index, row in enumerate(rows):
            _legacy_id, legacy_group, filename, text_content, original_name = row
            target = id_map.get(legacy_group)
            if target is None or target == all_id:
                summary["failed"] += 1
                continue
            if text_content:
                text = str(text_content)
                if text in existing_texts.get(target, ()):
                    summary["duplicates"] += 1
                else:
                    try:
                        store.add_text_emoji(target, text)
                        summary["texts"] += 1
                        existing_texts.setdefault(target, set()).add(text)
                    except Exception:
                        log.exception("legacy: cannot merge a text sticker")
                        summary["failed"] += 1
            else:
                group = store.get_group(target)
                source = os.path.join(os.path.abspath(str(directory)), EMOJI_DIR_NAME,
                                      group["name"], str(filename or ""))
                if not filename or not os.path.isfile(source):
                    summary["missing"] += 1
                else:
                    result = store.import_emoji(target, source, auto_convert=False)
                    if result == RESULT_OK:
                        summary["stickers"] += 1
                    elif result == RESULT_DUPLICATE:
                        summary["duplicates"] += 1
                    else:
                        summary["failed"] += 1
            if progress is not None:
                try:
                    progress(index + 1, total)
                except Exception:
                    log.exception("legacy: the merge progress callback failed")
        return summary
    finally:
        connection.close()


__all__ = ["DATABASE_NAME", "EMOJI_DIR_NAME", "describe", "looks_like_library",
           "merge_into"]
