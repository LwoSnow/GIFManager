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


def _numbered_group_name(base, index):
    # `base_N`, shortened if needed so the whole name stays within the limit.
    #
    # Parentheses are NOT allowed by the group-name validator, so the previous
    # `"name (2)"` suffix produced an INVALID name and `create_group` returned None;
    # the caller then did `int(None)` and the whole merge died with a TypeError.
    # `base_N` uses only characters the validator accepts.
    # `base_N`，必要时截短，使整个名称不超长。
    #
    # 分组名校验器"不"允许括号，因此旧的 `"name (2)"` 后缀产生的是非法名称，`create_group`
    # 返回 None；调用方随后 `int(None)`，整个合并以 TypeError 崩溃。`base_N` 只使用校验器
    # 接受的字符。
    from gifmanager.core.store.groups import MAX_GROUP_NAME_LENGTH

    suffix = f"_{index}"
    head = base[: max(1, MAX_GROUP_NAME_LENGTH - len(suffix))].rstrip()
    return head + suffix


def _unique_group_name(store, name, grp_type):
    # A group name that is free in the CURRENT library, or the id of an existing group of the
    # same type.
    #
    # Returns `(group_id, created)`; `group_id` is None when nothing could be created.
    # A same-named group of the SAME type is
    # reused, so merging is not a way to grow a duplicate default group.
    # A same-named group of the OTHER type cannot be reused (the store would refuse the
    # move), so a numbered suffix is used instead of silently dropping the stickers.
    #
    # # Why a legacy name is sanitised first
    #
    # 1.x accepted group names this release's validator rejects (slashes, brackets,
    # punctuation). Passing such a name straight to `create_group` returned None and the
    # merge crashed on `int(None)` after already creating earlier groups - a partial,
    # non-atomic merge. Legacy names are therefore cleaned into the accepted character set,
    # with a stable fallback, so ONE odd name cannot abort the whole upgrade.
    # 在当前素材库中可用的分组名，或同类型同名分组的 id。
    #
    # 返回 `(group_id, created)`；完全无法创建时 `group_id` 为 None。
    # 同名且"同类型"的分组被复用，因此合并不会每次多长一个"默认"；同名但"不同类型"的分组无法
    # 复用（存储会拒绝这种移动），于是使用带编号的后缀，而不是静默丢下那些贴纸。
    #
    # # 为什么先清洗旧名称
    #
    # 1.x 接受的分组名里有本发布校验器拒绝的字符（斜杠、括号、标点）。把这样的名称直接交给
    # `create_group` 会返回 None，而合并在已经创建了前面几个分组之后崩于 `int(None)`——一次
    # 部分完成、非原子的合并。因此旧名先被清洗进可接受的字符集，并带一个稳定兜底，使"一个"怪异
    # 名称无法中止整次升级。
    from gifmanager.core.store.groups import (MAX_GROUP_NAME_LENGTH,
                                              is_valid_group_name)

    base = str(name or "").strip()
    if not is_valid_group_name(base):
        cleaned = "".join(ch if (ch.isalnum() or ch in " _-") else "_"
                          for ch in base)
        cleaned = cleaned.strip()[:MAX_GROUP_NAME_LENGTH].strip(" _-")
        base = cleaned if cleaned and is_valid_group_name(cleaned) else "Imported"
    existing = store.get_group_by_name(base)
    if existing is not None:
        if existing["type"] == grp_type:
            return int(existing["id"]), False
        index = 2
        while True:
            candidate = _numbered_group_name(base, index)
            existing = store.get_group_by_name(candidate)
            if existing is None or existing["type"] == grp_type:
                break
            index += 1
        if existing is not None:
            return int(existing["id"]), False
        base = candidate
    created = store.create_group(base, grp_type)
    if created is not None:
        return int(created), True
    # The folder may already belong to another group, or the name may still be
    # unusable. Try numbered variants before giving up.
    # 目录可能已属于另一个分组，或该名称仍不可用。放弃之前先尝试带编号的变体。
    for index in range(2, 50):
        candidate = _numbered_group_name(base, index)
        if store.get_group_by_name(candidate) is not None:
            continue
        created = store.create_group(candidate, grp_type)
        if created is not None:
            return int(created), True
    log.warning("legacy: cannot create a group for legacy name %r", name)
    return None, False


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
        #
        # One transaction for every row, and one `known` hash set per target group.
        #
        # Measured before this: 600 small stickers cost 5.06 s on the GUI thread, because
        # `import_emoji` re-read the target group's hashes per file (O(n^2) SQL) and
        # committed per file (one WAL fsync each). Batching makes the same merge a single
        # commit, and the legacy `original_name` is passed through so the user's labels
        # survive: without it every merged sticker was renamed to its opaque file stem.
        # 所有行一个事务，每个目标分组一个 `known` 哈希集。
        #
        # 此前实测：600 个小贴纸在 GUI 线程上耗时 5.06 秒，因为 `import_emoji` 每个文件都
        # 重读目标分组的哈希（O(n²) SQL）并且逐文件提交（每次一次 WAL fsync）。批量合并只需
        # 一次提交，同时旧的 `original_name` 被透传，使使用者的标签得以保留：没有它，每张
        # 合并进来的贴纸都会被改成不可读的文件名。
        targets = sorted({gid for gid in id_map.values() if gid is not None})
        groups = {}
        known = {}
        existing_texts = {}
        for target_group in targets:
            group = store.get_group(target_group)
            if group is None:
                continue
            groups[target_group] = group
            known[target_group] = store.known_hashes(target_group)
            texts = {str(row["text_content"])
                     for row in store.get_emojis_by_group(target_group)
                     if (row["text_content"] or "") != ""}
            if texts:
                existing_texts[target_group] = texts
        # Legacy id -> the folder its files actually live in. The source path must use
        # the LEGACY group name, not the target group's name: a name that the current
        # validator had to sanitise ("表情/图片" -> "表情_图片"), or a group reused under a
        # translated name, would otherwise resolve to a folder that does not exist in the
        # old library and every file would be reported "missing".
        # 旧 id -> 其文件"实际"所在的目录。源路径必须使用"旧"分组名，而不是目标分组名：一个被
        # 当前校验器清洗过的名字（"表情/图片" -> "表情_图片"），或复用某个翻译名下的分组，否则
        # 会解析到旧素材库里并不存在的目录，于是每个文件都被报成"缺失"。
        legacy_names = {legacy["id"]: str(legacy["name"] or "")
                        for legacy in legacy_groups}
        rows = connection.execute(
            f"SELECT id, group_id, {filename_column}, {text_column}, {name_column} "
            f"FROM emojis ORDER BY id").fetchall()
        total = len(rows)
        source_root = os.path.abspath(str(directory))
        with store.transaction():
            for index, row in enumerate(rows):
                _legacy_id, legacy_group, filename, text_content, original_name = row
                target = id_map.get(legacy_group)
                if target is None or target == all_id or target not in groups:
                    summary["failed"] += 1
                elif text_content:
                    text = str(text_content)
                    if text in existing_texts.get(target, ()):
                        summary["duplicates"] += 1
                    else:
                        try:
                            store.add_text_emoji(target, text, commit=False)
                            summary["texts"] += 1
                            existing_texts.setdefault(target, set()).add(text)
                        except Exception:
                            log.exception("legacy: cannot merge a text sticker")
                            summary["failed"] += 1
                else:
                    folder = legacy_names.get(legacy_group) or groups[target]["name"]
                    source = os.path.join(source_root, EMOJI_DIR_NAME, folder,
                                          str(filename or ""))
                    if not filename or not os.path.isfile(source):
                        summary["missing"] += 1
                    else:
                        result = store.import_emoji(
                            target, source, auto_convert=False,
                            known=known[target],
                            display_name=str(original_name or ""),
                            commit=False)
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
