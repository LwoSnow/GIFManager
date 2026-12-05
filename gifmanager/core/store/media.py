"""Import and media-maintenance repository: conversion, dedup and batch import.

The dedup rule has to match BOTH hash columns. The same picture may be stored
as a converted GIF or as its raw source depending on the "auto-convert" setting,
so comparing only the stored hash let the same file be imported twice whenever
that setting changed.

导入与媒体维护仓储：转换、查重与批量导入。

查重规则必须同时匹配两个哈希列。同一张图可能因"自动转换"开关被存为转换后的 GIF
或原始文件，只比对存储哈希会导致同一文件在开关变化时被重复导入。
"""
import logging
import os
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor

from gifmanager.core.imaging import signatures
from gifmanager.core import fileops as file_ops
from gifmanager.core.store import schema
from gifmanager.core.store.emojis import (
    RESULT_DUPLICATE,
    RESULT_ERROR,
    RESULT_OK,
)

log = logging.getLogger("GIFManager")

# Above this many rows in one group, `conversion_plan` stops opening files to decide
# whether a GIF is oversized and returns every row as a candidate instead; the per-file
# worker makes that decision. Thousands of opens on the GUI thread before the progress
# dialog can paint is exactly the freeze the split API exists to avoid.
# 当一个分组的行数超过此值，`conversion_plan` 不再为判定 GIF 是否超大而打开文件，而是把
# 每一行都作为候选返回，由逐文件工作线程做这个判定。进度对话框能绘制之前就在 GUI 线程上
# 打开数千个文件，正是拆分 API 要避免的冻结。
PLAN_IO_THRESHOLD = 500

# Prefix for temporary conversion output / 临时转换输出的前缀
TEMP_PREFIX = "gm_conv_"

# How many downscaled send copies are kept per session. Sending the same oversized GIF
# repeatedly used to re-encode it on every click (~1.9 s each on the GUI thread); the
# cache makes a repeat instant. Small because each entry is a temporary GIF file.
# 每会话保留多少份降采样的发送副本。反复发送同一张超大 GIF 过去每次点击都重编码（GUI 线程上
# 每次约 1.9 秒）；缓存让重复发送瞬时完成。数字很小，因为每个条目都是一个临时 GIF 文件。
SEND_COPY_CACHE_LIMIT = 8


def _parallel_map(work, items, workers):
    # Run `work` over `items`, using a thread pool only when it can help. The
    # worker functions do pure file I/O; every database write stays on the
    # calling thread, because one sqlite3 connection is not thread safe.
    # 对 `items` 运行 `work`，仅在有益时使用线程池。worker 只做纯文件 I/O；所有
    # 数据库写入都留在调用线程，因为单个 sqlite3 连接不是线程安全的。
    if workers is None or workers <= 1 or len(items) <= 1:
        return [work(item) for item in items]
    with ThreadPoolExecutor(max_workers=int(workers)) as executor:
        return list(executor.map(work, items))


class MediaRepository:
    # Import pipeline plus library-wide conversion.
    # 导入流水线以及全库转换。

    # ---- duplicate pre-filter / 重复预过滤 -------------------------------

    def filter_already_imported(self, group_id, filepaths, hash_out=None):
        # Split `filepaths` into (new_files, skipped) by hashing the SOURCE file
        # and comparing against the group's known hashes.
        #
        # Hashing reads a file once; conversion decodes and re-encodes it, often
        # through a spawned ffmpeg process, and writes a temporary GIF — orders
        # of magnitude more work. This is what makes re-importing a 400-file QQ
        # pack nearly instant.
        #
        # `hash_out` collects {source path: md5} so the batch importer never
        # hashes the same file twice.
        # 通过计算源文件哈希并与该分组的已知哈希比对，把 `filepaths` 分为
        # （新文件, 跳过数）。
        #
        # 哈希只读一次文件；转换要解码、重编码（通常还要启动 ffmpeg 进程）并写入
        # 临时 GIF——开销高几个数量级。这正是重复导入 400 个 QQ 文件几乎瞬时的
        # 原因。
        #
        # `hash_out` 收集 {源路径: md5}，使批量导入不会对同一文件哈希两次。
        known = self.known_hashes(group_id)
        new_files = []
        skipped = 0
        for path in filepaths:
            try:
                digest = self._file_md5(path)
            except OSError:
                # Unreadable now: let the normal path report it /
                # 当前不可读：交给正常路径处理
                new_files.append(path)
                continue
            if hash_out is not None:
                hash_out[path] = digest
            if known and digest in known:
                skipped += 1
            else:
                new_files.append(path)
        return new_files, skipped

    def _temp_gif_path(self):
        return os.path.join(
            tempfile.gettempdir(), f"{TEMP_PREFIX}{uuid.uuid4().hex}.gif")

    def _prepare_store_file(self, src, auto_convert):
        # Decide what to store and under which extension.
        #
        # Returns (path_to_store, extension, temporary_path_or_None). The caller
        # owns the temporary file and must remove it.
        #
        # 决定存什么、以什么扩展名存。
        #
        # 返回 (要存储的路径, 扩展名, 临时路径或 None)。临时文件由调用方负责删除。
        ext = signatures.extension_of(src)
        store_ext = ext or ".gif"
        if auto_convert and self._converter.needs_gif_conversion(src):
            temp = self._temp_gif_path()
            if self._converter.convert_to_gif(src, temp):
                return temp, ".gif", temp
            log.warning("import: convert_to_gif failed for %s, store original", src)
            file_ops.remove_quietly(temp)
            return src, store_ext, None
        if signatures.content_kind(src) == signatures.KIND_GIF:
            store_ext = ".gif"
            # An oversized GIF pastes as a file attachment, so downscale it on
            # import (animation kept). This follows the auto-convert switch:
            # with it off the file is stored as-is and the send path
            # downscales on the fly.
            # 超大 GIF 会被当作文件附件粘贴，因此导入时降采样（保留动画）。此项
            # 跟随"自动转换"开关：关闭时原样入库，发送路径会即时降采样。
            if auto_convert:
                dimensions = self._converter.image_dimensions(src)
                if dimensions and max(dimensions) > signatures.MAX_GIF_DIM:
                    temp = self._temp_gif_path()
                    if self._converter.downscale_gif_if_needed(src, temp):
                        return temp, ".gif", temp
                    log.warning(
                        "import: downscale oversized gif failed for %s (dims=%s),"
                        " store original", src, dimensions)
                    file_ops.remove_quietly(temp)
                elif dimensions is None:
                    log.warning(
                        "import: cannot read dimensions of %s, store original", src)
        return src, store_ext, None

    @staticmethod
    def _find_duplicate(conn, group_id, hashes):
        for content_hash in hashes:
            row = conn.execute(
                "SELECT id, original_name FROM emojis WHERE group_id=? AND "
                "(content_hash=? OR (src_hash != '' AND src_hash=?)) LIMIT 1",
                (group_id, content_hash, content_hash)).fetchone()
            if row:
                return row
        return None

    # ---- single import / 单个导入 ---------------------------------------

    def import_emoji(self, group_id, filepath, auto_convert=True, known=None,
                     display_name=None, commit=True):
        # Import one file. Returns RESULT_OK, RESULT_DUPLICATE or RESULT_ERROR.
        #
        # `known` lets a batch caller pass the group's already-imported hash set
        # once instead of re-reading it for every file: `known_hashes(group_id)`
        # selects every row of the group, so a 1000-file import into a large
        # group paid that scan 1000 times (measured 1.37 ms per call on a
        # 2000-row group, growing linearly with the group). The set is updated
        # in place after each outcome so the next call sees it.
        #
        # `display_name` overrides the name derived from the file name. The 1.0.6
        # merge needs it: a legacy library stores its user-visible name in
        # `original_name` and keeps opaque file names on disk, so deriving the name
        # from the file turned every merged sticker into "a1b2c3d4".
        #
        # `commit=False` leaves the INSERT inside the caller's transaction. A batch
        # merger that commits per file pays one WAL fsync each (measured ~5 s for
        # 600 small stickers); the caller owns the transaction and commits once.
        # 导入一个文件。返回 RESULT_OK、RESULT_DUPLICATE 或 RESULT_ERROR。
        #
        # `known` 使批量调用方只需传入一次该分组"已导入哈希集合"，而不是每个文件都重读：
        # `known_hashes(group_id)` 会选出该分组的每一行，因此向大分组导入 1000 个文件
        # 会把这次扫描付 1000 遍（2000 行的分组实测每次 1.37 毫秒，且随分组线性增长）。
        # 该集合在每次结果之后原地更新，使下一次调用能看到它。
        #
        # `display_name` 覆盖由文件名推导的名称。1.0.6 合并需要它：旧库把用户可见名称存在
        # `original_name` 里、磁盘上却是不可读的文件名，因此从文件名推导会让每张合并进来的
        # 贴纸都变成 "a1b2c3d4"。
        #
        # `commit=False` 让 INSERT 留在调用方的事务里。逐文件提交的批量合并每文件付一次 WAL
        # fsync（600 个小贴纸实测约 5 秒）；由调用方持有事务并只提交一次。
        group = self.get_group(group_id)
        if not group or group["type"] != schema.TYPE_IMAGE:
            return RESULT_ERROR
        if not signatures.is_importable(filepath):
            return RESULT_ERROR
        if known is None:
            known = self.known_hashes(group_id)
        try:
            raw_hash = self._file_md5(filepath)
        except OSError:
            raw_hash = ""
        if raw_hash and raw_hash in known:
            return RESULT_DUPLICATE

        src, store_ext, temp = self._prepare_store_file(filepath, auto_convert)
        group_dir = os.path.join(self._emojis_dir, group["name"])
        os.makedirs(group_dir, exist_ok=True)
        # A full 32-hex-digit name. This used to be `uuid4().hex[:8]` - 32 bits -
        # and it was not checked against the directory, so a birthday collision
        # silently OVERWROTE an existing picture: two rows then referenced one
        # file, and deleting either one broke the other. 128 bits makes the
        # collision vanish; the file is still copied over an empty destination.
        # 完整的 32 位十六进制名字。这里过去是 `uuid4().hex[:8]`——32 位——且不与目录
        # 查重，因此生日碰撞会静默"覆盖"一张已有图片：两行随后引用同一个文件，删掉任
        # 一行都会让另一行裂图。128 位使碰撞消失；文件仍只复制到空目标上。
        dest = os.path.join(group_dir, f"{uuid.uuid4().hex}{store_ext}")
        try:
            # The COPY'S RESULT matters: `copy_file` and `copy_as_gif` return False for
            # an empty source or a failed write, and the return value used to be
            # discarded. A zero-byte file was then imported as a sticker whose content
            # hash was the empty file's hash, so the NEXT empty file was classified as
            # a duplicate of it - two silent failures for the price of one.
            # "复制的结果"很重要：`copy_file` 与 `copy_as_gif` 在源文件为空或写入失败时返回
            # False，而该返回值过去被丢弃。于是一个 0 字节文件被当作贴纸导入，其内容哈希
            # 就是空文件的哈希，因而"下一个"空文件会被判成它的重复——一次付出两个静默失败。
            if store_ext == ".gif":
                copied = self._converter.copy_as_gif(src, dest)
            else:
                copied = file_ops.copy_file(src, dest)
            if not copied:
                raise OSError(f"the copy produced no file: {dest}")
        except OSError:
            # `temp` is None when no temporary conversion file was produced, so
            # it must be checked before removal: passing None to `os.remove`
            # raises TypeError, which would mask the real OSError.
            # 未产生临时转换文件时 `temp` 为 None，因此删除前必须判空——把 None 传给
            # `os.remove` 会抛 TypeError，从而掩盖真正的 OSError。
            if temp:
                file_ops.remove_quietly(temp)
            return RESULT_ERROR
        try:
            content_hash = self._file_md5(dest)
        except OSError:
            file_ops.remove_quietly(dest)
            if temp:
                file_ops.remove_quietly(temp)
            return RESULT_ERROR

        incoming = {content_hash}
        if raw_hash:
            incoming.add(raw_hash)
        if self._find_duplicate(self._conn, group_id, incoming):
            file_ops.remove_quietly(dest)
            if temp:
                file_ops.remove_quietly(temp)
            known.update(incoming)
            return RESULT_DUPLICATE

        original_name = (str(display_name).strip()
                         if display_name is not None and str(display_name).strip()
                         else os.path.splitext(os.path.basename(filepath))[0])
        # Record the original source hash only when the stored bytes differ from
        # the source (conversion, downscale, or GIF87a->GIF89a upgrade), so the
        # "already imported" index stays complete without false matches.
        # 仅在存储字节与源文件不同（转换、降采样或 GIF87a→GIF89a 升级）时记录原始
        # 源哈希，使"已导入"索引保持完整且不产生误匹配。
        src_hash = raw_hash if (raw_hash and raw_hash != content_hash) else ""
        self._conn.execute(
            "INSERT INTO emojis (group_id, filename, original_name, content_hash,"
            " src_hash) VALUES (?,?,?,?,?)",
            (group_id, os.path.basename(dest), original_name, content_hash, src_hash))
        if commit:
            self._commit()
        known.update(incoming)
        if temp:
            file_ops.remove_quietly(temp)
        return RESULT_OK

    # ---- batch import / 批量导入 ----------------------------------------

    def import_emojis_batch(self, group_id, filepaths, workers=None,
                            auto_convert=True, src_hash_map=None,
                            cancel=None, failures=None):
        # Import many files. Returns (imported, duplicated + pre_skipped).
        #
        # `src_hash_map` supplies {path being imported: md5 of the ORIGINAL
        # source}. Required when the caller already converted the file elsewhere
        # (the >100-file progress path converts into the temp directory first and
        # then imports with auto_convert=False): hashing the temporary GIF as if
        # it were the source records a hash that can never match the user's file,
        # so the "already imported" pre-skip silently stops working for that
        # whole batch.
        #
        # `cancel` is a zero-argument callable checked by each worker BEFORE it
        # converts anything, so a cancelled batch returns quickly instead of
        # finishing every queued conversion. `failures`, when given, is appended with
        # (path, message) for every file that could not be imported - the batch
        # returns counts, and a count alone cannot tell the user WHICH file failed.
        #
        # 导入多个文件。返回 (已导入, 重复 + 预跳过)。
        #
        # `src_hash_map` 提供 {正在导入的路径: 原始源文件 md5}。当调用方已在别处
        # 转换过文件时（>100 文件的进度路径先转到临时目录再以 auto_convert=False
        # 导入）必须提供：把临时 GIF 当源文件哈希会记下一个永远匹配不上用户文件的
        # 哈希，整批的"已导入跳过"于是静默失效。
        #
        # `cancel` 是无参可调用对象，每个 worker 在转换"之前"检查它，因此被取消的批次会
        # 快速返回，而不是把排队的转换全部做完。`failures` 给定时，每个无法导入的文件都会
        # 被追加 (路径, 消息)——批次返回的是计数，而仅凭计数无法告诉用户"哪个文件"失败。
        src_hash_map = src_hash_map or {}
        group = self.get_group(group_id)
        if not group or group["type"] != schema.TYPE_IMAGE:
            return (0, 0)
        valid = [p for p in filepaths if signatures.is_importable(p)]
        if not valid:
            return (0, 0)
        valid, pre_skipped = self.filter_already_imported(group_id, valid)
        if not valid:
            return (0, pre_skipped)

        group_dir = os.path.join(self._emojis_dir, group["name"])
        os.makedirs(group_dir, exist_ok=True)

        def work(src):
            # Worker thread: convert -> copy (upgrading GIF87a) -> hash. No
            # database access happens here.
            # worker 线程：转换 → 复制（升级 GIF87a）→ 哈希。此处不访问数据库。
            if cancel is not None and cancel():
                return {"cancelled": True, "path": src}
            store = src
            temp = None
            dest = ""
            try:
                if src in src_hash_map:
                    src_hash = src_hash_map[src]
                else:
                    try:
                        src_hash = self._file_md5(src)
                    except OSError:
                        src_hash = ""
                store, store_ext, temp = self._prepare_store_file(src, auto_convert)
                store_ext = store_ext or ".gif"
                dest = os.path.join(group_dir, f"{uuid.uuid4().hex}{store_ext}")
                try:
                    # Same rule as the single-file path: a copy that returns False
                    # leaves an empty or missing file, which must not become a row.
                    # 与单文件路径同一条规则：返回 False 的复制会留下空文件或根本没有文件，
                    # 而它不得变成一行记录。
                    if store_ext == ".gif":
                        copied = self._converter.copy_as_gif(store, dest)
                    else:
                        copied = file_ops.copy_file(store, dest)
                    if not copied:
                        raise OSError(f"the copy produced no file: {dest}")
                    digest = self._file_md5(dest)
                except OSError as exc:
                    file_ops.remove_quietly(dest)
                    if failures is not None:
                        failures.append((src, str(exc) or "conversion failed"))
                    return {"failed": True, "path": src}
            except Exception as exc:
                file_ops.remove_quietly(dest)
                if failures is not None:
                    failures.append((src, str(exc) or "conversion failed"))
                return {"failed": True, "path": src}
            finally:
                # Always clean the temporary GIF, even when the copy or the hash
                # failed: a failed copy otherwise leaves gm_conv_*.gif behind.
                # `temp` is None when the source needed no conversion.
                # 复制或哈希失败时也清理临时 GIF：否则失败的复制会在临时目录残留
                # gm_conv_*.gif。源文件无需转换时 `temp` 为 None。
                if temp:
                    file_ops.remove_quietly(temp)
            recorded = src_hash if (src_hash and src_hash != digest) else ""
            return {
                "dest": dest,
                "hash": digest,
                "src_hash": recorded,
                "original_name": os.path.splitext(os.path.basename(src))[0],
            }

        results = _parallel_map(work, valid, workers)

        # Calling thread: duplicate check and a single transaction for the
        # batch insert.
        # 调用线程：查重，并用单个事务完成批量插入。
        existing = self._existing_hashes(group_id)
        imported = 0
        duplicated = 0
        with self.transaction() as conn:
            for result in results:
                if not result or result.get("failed") or result.get("cancelled"):
                    continue
                src_hash = result.get("src_hash", "")
                if result["hash"] in existing or (src_hash and src_hash in existing):
                    duplicated += 1
                    file_ops.remove_quietly(result["dest"])
                    continue
                existing.add(result["hash"])
                if src_hash:
                    existing.add(src_hash)
                conn.execute(
                    "INSERT INTO emojis (group_id, filename, original_name,"
                    " content_hash, src_hash) VALUES (?,?,?,?,?)",
                    (group_id, os.path.basename(result["dest"]),
                     result["original_name"], result["hash"], src_hash))
                imported += 1
        # Pre-skipped files count as duplicates so the caller's "skipped" total
        # reflects everything that was filtered.
        # 预跳过的文件同样计入重复数，使调用方的"跳过"统计完整反映被过滤的文件。
        return (imported, duplicated + pre_skipped)

    # ---- library-wide conversion / 全库转换 ------------------------------

    def convert_library_to_gif(self, progress_cb=None, workers=None):
        # Convert every non-GIF image in every group to GIF, and downscale
        # oversized GIFs. On success the original file is deleted and the row is
        # updated (the content hash becomes the GIF hash, the source hash keeps
        # the original). A converted file that duplicates existing content in
        # the same group removes the redundant row instead.
        #
        # Returns (converted, failed, deduped).
        #
        # `progress_cb(index, total, filename)` is invoked between rows, and once
        # more with an empty filename at the end so a progress dialog can settle
        # at 100%.
        #
        # # Why the work is split into `conversion_plan` + `convert_rows_to_gif`
        #
        # A library-wide conversion can run for minutes, and the GUI front-end must be
        # able to breathe and cancel between chunks. This entry point stays for
        # callers that want the whole thing at once; the front-end drives the two
        # smaller methods one group / one small batch per event-loop turn.
        # 把每个分组内的非 GIF 图片转为 GIF，并降采样超大 GIF。成功后删除原文件并
        # 更新行（内容哈希变为 GIF 哈希，源哈希保留原值）。转换结果与同组已有内容
        # 重复时删除冗余行。
        #
        # 返回 (已转换, 失败, 去重)。
        #
        # `progress_cb(index, total, filename)` 在行之间调用，最后再以空文件名调用
        # 一次，使进度对话框能停在 100%。
        #
        # # 为什么拆成 `conversion_plan` + `convert_rows_to_gif`
        #
        # 全库转换可能持续数分钟，GUI 前端必须能在分块之间呼吸并取消。本入口保留给
        # 想要"一次做完"的调用方；前端则按"一个分组 / 一小批文件"逐事件循环推进这两个
        # 更小的方法。
        pending = []
        groups = self._conn.execute(
            "SELECT id FROM groups WHERE type='image' ORDER BY id").fetchall()
        for group in groups:
            pending.extend(self.conversion_plan(group["id"]))
        return self.convert_rows_to_gif(pending, progress_cb=progress_cb,
                                        workers=workers)

    def conversion_plan(self, group_id):
        # Rows in ONE image group that MAY need re-encoding, in row order.
        #
        # # Why large groups get a coarse plan
        #
        # Deciding precisely whether a GIF needs downscaling requires opening it. That is
        # cheap for a handful of files but NOT for a group of thousands: the earlier
        # version opened every GIF in the group HERE, on the GUI thread, before the
        # progress dialog could even paint. Small groups keep the precise scan (they cost
        # nothing), while a group above `PLAN_IO_THRESHOLD` returns every row as a
        # candidate and lets `_convert_one` - which runs on the conversion pool and has to
        # open the file anyway - decide to skip it.
        # "一个"图片分组内"可能"需要重新编码的行，按行序返回。
        #
        # # 为什么大分组拿到的是粗计划
        #
        # 精确判定一个 GIF 是否需要降采样必须打开它。对少量文件很便宜，但对数千文件的分组
        # "不"便宜：早先版本在这里、在 GUI 线程上打开该分组的每个 GIF，而进度对话框连绘制都
        # 还做不到。小分组保留精确扫描（它们不花什么代价），超过 `PLAN_IO_THRESHOLD` 的分组
        # 把每一行都作为候选返回，由 `_convert_one`——它本来就要在转换线程池上打开文件——决定
        # 跳过。
        rows = self._conn.execute(
            "SELECT e.id, e.group_id, e.filename, e.content_hash, e.src_hash,"
            " g.name AS gname FROM emojis e JOIN groups g ON e.group_id=g.id"
            " WHERE e.group_id=? AND g.type='image' AND e.filename != ''"
            " ORDER BY e.id", (int(group_id),)).fetchall()
        if len(rows) > PLAN_IO_THRESHOLD:
            return [dict(row) for row in rows]
        pending = []
        for row in rows:
            path = os.path.join(self._emojis_dir, row["gname"], row["filename"])
            if signatures.needs_conversion(path):
                pending.append(dict(row))
                continue
            if signatures.content_kind(path) == signatures.KIND_GIF:
                dimensions = self._converter.image_dimensions(path)
                if dimensions and max(dimensions) > signatures.MAX_GIF_DIM:
                    pending.append(dict(row))
        return pending

    def convert_rows_to_gif(self, rows, progress_cb=None, workers=None):
        # Re-encode the given row dicts (from `conversion_plan`) and update the table.
        #
        # Returns (converted, failed, deduped). `progress_cb` keeps the
        # (index, total, filename) contract of `convert_library_to_gif`.
        #
        # # One transaction, and files deleted only AFTER it commits
        #
        # This used to write and COMMIT once per row, and delete the ORIGINAL file
        # before that commit. Two consequences, both measured:
        #   * every converted image paid a WAL fsync - 2000 images cost 6.8 s of
        #     pure disk synchronisation (3.4 ms/commit) on the GUI thread;
        #   * a failed write after the delete left a row pointing at a file that no
        #     longer existed, i.e. a permanently broken sticker in exactly the
        #     situation (disk full during a library-wide conversion) where the
        #     write is most likely to fail.
        # So the database work happens in ONE transaction, and the source files are
        # removed only once that transaction is committed. On failure the new GIFs
        # of this batch are deleted instead and the originals stay untouched.
        # 重新编码给定的行字典（来自 `conversion_plan`）并更新表。
        #
        # 返回 (已转换, 失败, 去重)。`progress_cb` 保持
        # `convert_library_to_gif` 的 (index, total, filename) 约定。
        #
        # # 一个事务，且只有提交"之后"才删文件
        #
        # 这里过去逐行写入并"提交"，而且在提交前就删掉原始文件。两个后果都是实测的：
        #   * 每张转换后的图片都付一次 WAL fsync——2000 张图仅磁盘同步就 6.8 秒
        #     （每次提交 3.4 毫秒），且发生在 GUI 线程上；
        #   * 删除之后写入失败会让行指向一个已不存在的文件，即一张永久裂图的贴纸——而这恰好
        #     发生在最可能写入失败的场景（全库转换期间磁盘写满）。
        # 因此数据库工作放在"一个"事务里，源文件只有在事务提交后才删除。失败时改为删除本批
        # 新生成的 GIF，原始文件保持不动。
        pending = list(rows)
        total = len(pending)
        results = _parallel_map(self._convert_one, pending, workers)
        converted = 0
        failed = 0
        deduped = 0
        removals = []
        try:
            with self.transaction() as conn:
                for index, (emoji, result) in enumerate(results):
                    if progress_cb is not None:
                        progress_cb(index, total, emoji["filename"])
                    outcome, removal = self._apply_conversion(conn, emoji, result)
                    removals.append(removal)
                    if outcome == "converted":
                        converted += 1
                    elif outcome == "deduped":
                        deduped += 1
                    elif outcome == "failed":
                        failed += 1
                    # "skipped": a candidate the worker found already fine. Neither a
                    # success nor a failure, and must not inflate either count.
                    # "skipped"：工作线程发现"本来就无需处理"的候选行。既不是成功也不是失败，
                    # 不得计入任一计数。
        except BaseException:
            # Rolled back: nothing references this batch's new GIFs, so drop them and
            # leave every original where it was.
            # 已回滚：没有任何东西引用本批新生成的 GIF，因此删掉它们，并让每个原始文件原地保留。
            for _emoji, result in results:
                if isinstance(result, tuple):
                    file_ops.remove_quietly(result[1])
            raise
        # Committed: the rows point at the new files now, so the old ones are
        # unreferenced. Deleting them can only leak disk if it fails, never break a row.
        # 已提交：行现在指向新文件，因此旧文件已无人引用。删除失败最多泄漏磁盘，绝不会弄坏行。
        for removal in removals:
            if not removal:
                continue
            src, dst = removal
            file_ops.remove_quietly(src)
            if dst:
                file_ops.remove_quietly(dst)
        if progress_cb is not None and total:
            progress_cb(total, total, "")
        return (converted, failed, deduped)

    def _apply_conversion(self, conn, emoji, result):
        # Apply one conversion result to the table. Returns (outcome, removal):
        # outcome is "converted"/"deduped"/"failed" and removal is the (src, dst)
        # pair to delete after the transaction commits, or None.
        # Database work only, on the caller's connection and inside its transaction.
        # 把一个转换结果写入表。返回 (结果, 待删文件)：结果是 "converted"/"deduped"/
        # "failed"，待删文件是事务提交后要删除的 (src, dst) 对，或 None。
        # 只做数据库操作，使用调用方的连接并位于其事务之内。
        if result == "skip":
            return ("skipped", None)
        if result is None:
            return ("failed", None)
        src, dst, new_hash = result
        duplicate = conn.execute(
            "SELECT id FROM emojis WHERE group_id=? AND content_hash=? AND id!=?",
            (emoji["group_id"], new_hash, emoji["id"])).fetchone()
        if duplicate:
            conn.execute("DELETE FROM emojis WHERE id=?", (emoji["id"],))
            return ("deduped", (src, dst))
        conn.execute(
            "UPDATE emojis SET filename=?, content_hash=?, src_hash=?"
            " WHERE id=?",
            (os.path.basename(dst), new_hash,
             emoji["src_hash"] or emoji["content_hash"], emoji["id"]))
        return ("converted", (src, ""))

    def _convert_one(self, emoji):
        # Convert one row's file to a temporary GIF next to it. Pure file work: no
        # database access, so `_parallel_map` can run it off the GUI thread.
        #
        # Returns `(emoji, "skip")` when the row needs no work. A large group's plan is
        # coarse (every row is a candidate, see `conversion_plan`), so this is where the
        # decision "this GIF is already small enough" is made - on the conversion pool,
        # where opening the file is free of GUI-thread cost.
        # 把一行的文件转为旁边的临时 GIF。纯文件操作：不碰数据库，因此
        # `_parallel_map` 可以在 GUI 线程之外运行它。
        #
        # 当该行无需处理时返回 `(emoji, "skip")`。大分组的计划是粗的（每一行都是候选，见
        # `conversion_plan`），因此"这个 GIF 已经够小"的判定放在这里——在转换线程池上，那里
        # 打开文件不占用 GUI 线程。
        src = os.path.join(self._emojis_dir, emoji["gname"], emoji["filename"])
        dst = os.path.join(
            self._emojis_dir, emoji["gname"], f"{uuid.uuid4().hex}.gif")
        if signatures.content_kind(src) == signatures.KIND_GIF:
            dimensions = self._converter.image_dimensions(src)
            if dimensions is None or max(dimensions) <= signatures.MAX_GIF_DIM:
                return (emoji, "skip")
            ok = self._converter.downscale_gif_if_needed(src, dst)
        else:
            ok = self._converter.convert_to_gif(src, dst)
        if not ok:
            log.warning("convert_library: convert/downscale failed for %s", src)
            file_ops.remove_quietly(dst)
            return (emoji, None)
        try:
            digest = self._file_md5(dst)
        except OSError:
            file_ops.remove_quietly(dst)
            return (emoji, None)
        return (emoji, (src, dst, digest))

    # ---- send-copy maintenance / 发送副本维护 ---------------------------

    def is_oversized_gif(self, filepath):
        # True when the file is a GIF whose longer side exceeds MAX_GIF_DIM,
        # i.e. likely to be pasted as a file attachment by a chat application.
        # 文件是 GIF 且较长边超过 MAX_GIF_DIM（聊天软件大概率将其作为文件附件粘贴）
        # 时为 True。
        if not signatures.has_gif_signature(filepath):
            return False
        dimensions = self._converter.image_dimensions(filepath)
        if dimensions is None:
            log.warning("is_oversized_gif: cannot read dimensions of %s", filepath)
            return False
        return max(dimensions) > signatures.MAX_GIF_DIM

    def make_send_copy(self, filepath):
        # Write a downscaled temporary GIF for the clipboard, or None.
        #
        # The caller owns the returned path and must clean it up; the store
        # tracks it in `_pending_send_temps` so `cleanup_send_temps` can drop
        # everything at shutdown.
        #
        # # Why the result is cached per source file
        #
        # Downscaling a 60-frame 800x800 GIF takes about 1.9 s and happens SYNCHRONOUSLY on
        # the GUI thread on EVERY click (measured twice: 1.92 s and 1.75 s, no cache). A
        # sticker sent ten times re-encoded ten times, and each call left another temporary
        # GIF behind until shutdown. The cache is keyed by the source path and validated
        # against mtime/size, so an edit invalidates it, and it is bounded.
        # 为剪贴板生成一份降采样的临时 GIF，失败返回 None。
        #
        # 返回的路径由调用方负责清理；存储把它记入 `_pending_send_temps`，使
        # `cleanup_send_temps` 可以在退出时统一清理。
        #
        # # 为什么按源文件缓存结果
        #
        # 一个 60 帧 800x800 的 GIF 降采样约需 1.9 秒，而它"每次点击"都在 GUI 线程上"同步"
        # 发生（两次实测 1.92 秒与 1.75 秒，无缓存）。一张贴纸发送十次就重编码十次，而且每次
        # 调用都在退出前留下另一个临时 GIF。缓存以源路径为键、用 mtime/size 校验（因此编辑会
        # 使其失效），并且有界。
        try:
            stat = os.stat(filepath)
        except OSError:
            return None
        cache = getattr(self, "_send_copy_cache", None)
        if cache is None:
            cache = {}
            self._send_copy_cache = cache
        cached = cache.get(filepath)
        if cached is not None:
            mtime_ns, size, cached_path = cached
            if (mtime_ns == stat.st_mtime_ns and size == stat.st_size
                    and os.path.isfile(cached_path)):
                return cached_path
            self.cleanup_send_temp(cached_path)
            cache.pop(filepath, None)
        try:
            handle, temp = tempfile.mkstemp(suffix=".gif", prefix="gm_send_")
            os.close(handle)
        except OSError as exc:
            log.warning("make_send_copy: mkstemp failed -> %s", exc)
            return None
        if not self._converter.downscale_gif_if_needed(filepath, temp):
            log.warning("make_send_copy: downscale failed for %s", filepath)
            file_ops.remove_quietly(temp)
            return None
        self._pending_send_temps.add(temp)
        cache[filepath] = (stat.st_mtime_ns, stat.st_size, temp)
        while len(cache) > SEND_COPY_CACHE_LIMIT:
            oldest_path = next(iter(cache))
            _mtime, _size, evicted = cache.pop(oldest_path)
            self.cleanup_send_temp(evicted)
        return temp

    def cleanup_send_temp(self, path):
        # Drop one tracked temp, and any cache entry pointing at it.
        # 删除一份已记录的临时文件，以及指向它的缓存条目。
        self._pending_send_temps.discard(path)
        cache = getattr(self, "_send_copy_cache", None)
        if cache:
            for source, value in list(cache.items()):
                if value[2] == path:
                    cache.pop(source, None)
                    break
        return file_ops.remove_quietly(path)

    def cleanup_send_temps(self):
        # Remove every tracked send copy; returns the number removed. Called at
        # shutdown, replacing the previous per-file timer so the core layer needs
        # no event loop.
        # 清理所有已记录的发送副本，返回删除数量。退出时调用，替代此前每个文件一个
        # 定时器的做法，使核心层不需要事件循环。
        removed = 0
        for path in list(self._pending_send_temps):
            if self.cleanup_send_temp(path):
                removed += 1
        getattr(self, "_send_copy_cache", {}).clear()
        return removed

    def pending_send_temps(self):
        return set(self._pending_send_temps)


__all__ = ["MediaRepository", "TEMP_PREFIX"]
