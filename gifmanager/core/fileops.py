"""Portable filesystem helpers used by the data store.

The retry policies here are per-platform by design: a Windows process that holds
a GIF open blocks `unlink` until it lets go, while a POSIX `unlink` of an open
file always succeeds. Rather than sprinkling sleeps everywhere, the policy is a
parameter so the platform layer decides.

数据存储使用的可移植文件系统辅助函数。

这里的重试策略按平台设计：Windows 上持有 GIF 的进程会阻塞 `unlink` 直到释放，
而 POSIX 上删除已打开的文件总是成功。与其到处睡等，不如把策略做成参数，由平台层
决定。
"""
import hashlib
import logging
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("GIFManager")

# Windows: a thumbnail decode or GIF playback teardown can hold a file for a
# few hundred milliseconds. 5 tries x 0.2 s covers that comfortably.
# Windows：缩略图解码或 GIF 播放收尾可能占用文件数百毫秒。5 次 × 0.2 秒足以覆盖。
WINDOWS_RETRY = (5, 0.2)

# POSIX: `unlink` of an open file succeeds, so a single attempt is enough and
# the sleep would only delay a genuine failure.
# POSIX：删除已打开的文件会成功，因此一次尝试足够，睡等只会拖延真正的失败。
POSIX_RETRY = (1, 0.0)


def retry_policy():
    # (attempts, delay) appropriate for the running system /
    # 适合当前系统的 (尝试次数, 间隔)
    return WINDOWS_RETRY if os.name == "nt" else POSIX_RETRY


def file_md5(path):
    # Chunked MD5 of a file: 1 MiB reads keep memory flat for large stickers.
    # 分块计算文件 MD5：每次读 1MiB，大表情包下内存占用平稳。
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def md5_of_bytes(data):
    return hashlib.md5(data).hexdigest()


def remove_dir_retry(path, tries=None, delay=None):
    # Remove a directory tree, retrying while a transient lock is held. Never
    # raises, so a caller such as "delete group" is not blocked by a lock that
    # is about to be released. Returns True when the directory is gone.
    # 删除目录树，遇到瞬态占用时重试。不抛异常，使"删除分组"之类的调用方不会被
    # 一个即将释放的占用阻塞。目录已消失时返回 True。
    if tries is None or delay is None:
        default_tries, default_delay = retry_policy()
        tries = default_tries if tries is None else tries
        delay = default_delay if delay is None else delay
    for attempt in range(tries):
        try:
            shutil.rmtree(path)
            return True
        except OSError:
            if attempt == tries - 1:
                break
            if delay:
                time.sleep(delay)
    shutil.rmtree(path, ignore_errors=True)
    return not os.path.isdir(path)


def unique_path(directory, filename):
    # Resolve a name collision inside `directory` by appending `_1`, `_2`, ...
    # before the extension. Used when moving a card into a group that already
    # holds a file of the same name — silently overwriting would destroy data.
    # 在 `directory` 内解决重名：在扩展名前追加 `_1`、`_2`…。用于把卡片移入已存在
    # 同名文件的分组——静默覆盖会丢数据。
    candidate = os.path.join(directory, filename)
    if not os.path.exists(candidate):
        return candidate
    base, ext = os.path.splitext(filename)
    index = 1
    while True:
        candidate = os.path.join(directory, f"{base}_{index}{ext}")
        if not os.path.exists(candidate):
            return candidate
        index += 1


def move_file(src, dst):
    # Move ONE file, degrading gracefully like `rename_dir` does for a tree.
    #
    # `os.replace` is atomic and works across a rename within one volume;
    # `shutil.move` falls back to a copy for a cross-device move; the explicit
    # copy + unlink is the last resort when the source is held open. Returns True
    # when the file exists at `dst` and no longer at `src`.
    #
    # This exists because `rename_dir` is NOT a file-mover: its first line
    # returns True for anything that is not a directory, so handing a FILE to it
    # (as the legacy builtin-group repair once did) silently "succeeded" while
    # moving nothing, and the rows were then repointed at files that were never
    # moved.
    # 移动"单个"文件，像 `rename_dir` 对目录树那样优雅降级。
    #
    # `os.replace` 是原子的，适用于同卷内重命名；`shutil.move` 对跨设备移动退化为
    # 复制；显式复制加 unlink 是最后兜底。当文件位于 `dst` 且不在 `src` 时返回 True。
    #
    # 本函数存在的原因是：`rename_dir` 不是文件搬运器——其第一行对任何不是目录的
    # 输入直接返回 True，因此把"文件"交给它（遗留内置分组修复曾如此）会静默"成功"
    # 而什么都没移动，随后行被改指向从未移动过的文件。
    try:
        os.replace(src, dst)
    except OSError:
        try:
            shutil.move(src, dst)
        except OSError:
            try:
                shutil.copy2(src, dst)
            except OSError:
                return False
            try:
                os.remove(src)
            except OSError:
                # The copy succeeded but the source is still there: the file is
                # reachable at the destination, which is what the caller needs.
                # 复制成功但源文件仍在：目标处已可访问，这正是调用方需要的。
                return True
    return os.path.isfile(dst) and not os.path.exists(src)


def rename_dir(old_dir, new_dir):
    # Rename a directory, degrading gracefully when a file inside is still open.
    #
    # `os.rename` is atomic but fails outright on Windows when any file in the
    # tree is held; `shutil.move` retries through a copy for cross-device moves;
    # a full copy does not need exclusive access at all, so it is the last
    # resort. Returns True only when the old directory is actually GONE: the
    # copy fallback used to return True even when `rmtree` failed, which left two
    # directory trees alive while reporting a successful rename - and the caller
    # then kept the new name, so every later rename saw a stale source.
    #
    # 重命名目录，在内部文件仍被占用时优雅降级。
    #
    # `os.rename` 是原子的，但 Windows 上目录树内有文件被占用时直接失败；
    # `shutil.move` 对跨设备移动会退化为复制；整目录复制完全不要求独占访问，
    # 因此作为最后兜底。仅当旧目录"确实消失"时返回 True：复制兜底过去在 `rmtree`
    # 失败时也返回 True，导致两棵目录树同时存在却报告重命名成功——而调用方随后保留
    # 新名称，之后每次重命名都会看到一个陈旧的源目录。
    if not os.path.isdir(old_dir):
        return True
    if os.path.exists(new_dir):
        # `shutil.move` on an EXISTING destination directory does not fail: it
        # moves the source INSIDE it (`new_dir/<old name>/`). The caller would then
        # keep the new name and every row of the group would point one level above
        # the files that are actually there - an entire group of broken cards from
        # one rename. Merge the trees explicitly instead, and only report success
        # when the old directory is really gone.
        # 目标目录已存在时，`shutil.move` 并不会失败：它把源目录移"进"目标里面
        # （`new_dir/<旧名>/`）。调用方随后会保留新名称，而该组的每一行都会指向实际文件
        # 所在的上一级——一次改名就让整组卡片裂图。这里改为显式合并两棵树，并且只有旧目录
        # 确实消失时才报告成功。
        if not os.path.isdir(new_dir):
            return False
        try:
            shutil.copytree(old_dir, new_dir, dirs_exist_ok=True)
            shutil.rmtree(old_dir, ignore_errors=True)
        except OSError:
            return False
        return not os.path.isdir(old_dir)
    try:
        os.rename(old_dir, new_dir)
        return True
    except OSError:
        pass
    try:
        shutil.move(old_dir, new_dir)
        return True
    except OSError:
        pass
    try:
        shutil.copytree(old_dir, new_dir, dirs_exist_ok=True)
        shutil.rmtree(old_dir, ignore_errors=True)
    except OSError:
        return False
    return not os.path.isdir(old_dir)


def copy_upgrading_gif(src, dst):
    # Copy a file, upgrading a GIF87a header to GIF89a on the way.
    #
    # GIF89a is a strict superset of GIF87a, so rewriting only the 6-byte
    # version header is lossless. Chat applications treat a GIF87a file as a
    # generic attachment, so the upgrade is what makes an old sticker paste as
    # an emoji. Pillow must NOT be used here: it quantises large images and
    # loses most of the pixels.
    # 复制文件，并把 GIF87a 头升级为 GIF89a。
    #
    # GIF89a 是 GIF87a 的严格超集，只改写 6 字节版本头完全无损。聊天软件会把
    # GIF87a 文件当作普通附件，这一升级正是老表情能作为表情包粘贴的原因。这里
    # 绝不能用 Pillow：它会量化大图并丢失大部分像素。
    with open(src, "rb") as source:
        head = source.read(6)
        with open(dst, "wb") as target:
            if head == b"GIF87a":
                target.write(b"GIF89a")
            else:
                target.write(head)
            shutil.copyfileobj(source, target)
    return os.path.isfile(dst) and os.path.getsize(dst) > 0


def copy_file(src, dst):
    # Plain copy preserving the modification time / 保留修改时间的普通复制
    shutil.copy2(src, dst)
    return os.path.isfile(dst) and os.path.getsize(dst) > 0


# Files that are WRITTEN IN PLACE and therefore must be COPIED, never hard-linked.
# SQLite's database and its WAL/SHM companions are the only such files this
# application stores; every emoji image is immutable, so linking it is safe and
# near-instant.
# 会被"原地写入"、因此必须"复制"而不能硬链接的文件。SQLite 数据库及其 WAL/SHM 伴生
# 文件是本应用唯一属于此类的文件；每张表情图片都是不可变的，因此链接它们安全且近乎瞬时。
IN_PLACE_SUFFIXES = (".db", ".db-wal", ".db-shm")


def link_or_copy_file(source, destination):
    # Share the file's inode when the filesystem supports it, copy otherwise.
    #
    # Returns "linked" or "copied" (or raises OSError when both fail). A hard link
    # means the bytes exist once: the old and the new directory both point at them,
    # deleting either path keeps the other alive. That is exactly the semantics an
    # upgrade needs, and for a multi-gigabyte library it turns a minute of copying
    # into a few hundred milliseconds of directory entries.
    # 文件系统支持时共享 inode，否则复制。
    #
    # 返回 "linked" 或 "copied"（两者都失败时抛 OSError）。硬链接意味着字节只存一份：
    # 旧目录与新目录都指向它，删掉任一路径另一份仍存在。这正是升级所需的语义，而对
    # 多 GB 素材库，它把一分钟的复制变成几百毫秒的目录项。
    try:
        os.link(source, destination)
        return "linked"
    except OSError:
        copy_file(source, destination)
        return "copied"


def _adopt_link(pair):
    # One file for the parallel phase of `adopt_tree`. Top level so it can be
    # submitted to the pool without a closure per file.
    # `adopt_tree` 并行阶段处理一个文件。放在模块级，使它无需为每个文件创建一个闭包就能
    # 提交给线程池。
    source, destination = pair
    try:
        return link_or_copy_file(source, destination)
    except OSError:
        return "failed"


def _cancel_requested(cancel):
    # Accept a callable OR a `threading.Event`: both spell "the user pressed cancel".
    # 接受可调用对象"或" `threading.Event`：两者都表示"用户按了取消"。
    if cancel is None:
        return False
    if callable(cancel):
        return bool(cancel())
    checker = getattr(cancel, "is_set", None)
    return bool(checker and checker())


def adopt_tree(source, destination, progress=None, cancel=None):
    # Bring a legacy data directory into this release's directory.
    #
    # Database files are COPIED because this application writes them in place; a
    # hard-linked database would mean editing the OLD library's file. Everything else
    # (the emoji images) is hard-linked when possible, so the old library keeps
    # working and the upgrade costs directory entries rather than bytes.
    #
    # # Cancellation is safe because the database is copied LAST
    #
    # `cancel` is checked between small batches of image links. A cancelled run
    # removes the files IT created and returns `cancelled=True` WITHOUT copying the
    # database, so the caller can leave the "migration incomplete" marker and retry
    # on the next start. Copying the database first would make a cancelled run look
    # like a completed one, because its presence is what marks adoption as done.
    #
    # Returns a counts mapping: linked / copied / failed / files / cancelled.
    # 把旧数据目录纳入本次发布的数据目录。
    #
    # 数据库文件会"复制"，因为本应用会原地写入它们；硬链接的数据库意味着在改"旧"库的
    # 文件。其余内容（表情图片）在可能时硬链接，因此旧库仍可用，而升级的代价是目录项
    # 而不是字节。
    #
    # # 取消是安全的，因为数据库最后才复制
    #
    # `cancel` 在图片链接的小批之间检查。被取消的运行会删除"它自己创建"的文件并返回
    # `cancelled=True`，且"不"复制数据库，因此调用方可以留下"迁移未完成"标记并在下次
    # 启动重试。先复制数据库会让被取消的运行看起来像已完成——数据库的存在正是"接收完成"
    # 的标记。
    #
    # 返回计数映射：linked / copied / failed / files / cancelled。
    counts = {"linked": 0, "copied": 0, "failed": 0, "files": 0,
              "cancelled": False}
    os.makedirs(destination, exist_ok=True)
    total = 0
    for _root, _dirs, names in os.walk(source):
        total += len(names)
    if progress is not None:
        try:
            progress(0, total)
        except Exception:
            log.exception("adopt_tree: the progress callback failed")

    pending = []
    databases = []
    created = []
    done = 0
    for root, _dirs, names in os.walk(source):
        relative = os.path.relpath(root, source)
        target_dir = (destination if relative == "."
                      else os.path.join(destination, relative))
        try:
            os.makedirs(target_dir, exist_ok=True)
        except OSError:
            counts["failed"] += len(names)
            continue
        for name in names:
            src = os.path.join(root, name)
            dst = os.path.join(target_dir, name)
            counts["files"] += 1
            if os.path.exists(dst):
                # Never overwrite what the new directory already owns. A resumed or
                # repeated adoption must be idempotent.
                # 绝不覆盖新目录已拥有的内容。被恢复或重复的接收必须是幂等的。
                done += 1
                continue
            if name.lower().endswith(IN_PLACE_SUFFIXES):
                databases.append((src, dst))
            else:
                pending.append((src, dst))

    def report():
        if progress is None or not total:
            return
        try:
            progress(min(total, done), total)
        except Exception:
            log.exception("adopt_tree: the progress callback failed")

    cancelled = False
    workers = min(8, os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=workers,
                            thread_name_prefix="adopt") as pool:
        for start in range(0, len(pending), 128):
            if _cancel_requested(cancel):
                cancelled = True
                break
            batch = pending[start:start + 128]
            outcomes = list(pool.map(_adopt_link, batch))
            for (src_unused, dst), outcome in zip(batch, outcomes):
                if outcome == "linked":
                    counts["linked"] += 1
                elif outcome == "copied":
                    counts["copied"] += 1
                else:
                    counts["failed"] += 1
                if outcome != "failed":
                    created.append(dst)
                done += 1
            report()

    if cancelled:
        for path in created:
            remove_quietly(path)
        counts["cancelled"] = True
        return counts

    # Databases last, and never cancelled: once this phase starts it is only a few
    # small files, and leaving half a database behind would be worse than waiting.
    # 数据库最后处理，且不可取消：这一阶段只有几个小文件，留下半个数据库比多等一会更糟。
    for src, dst in databases:
        try:
            if not copy_file(src, dst):
                remove_quietly(dst)
                raise OSError(f"empty database file: {src}")
            counts["copied"] += 1
        except OSError:
            counts["failed"] += 1
        done += 1
        report()
    if progress is not None and total:
        try:
            progress(total, total)
        except Exception:
            log.exception("adopt_tree: the progress callback failed")
    return counts


def remove_quietly(path):
    # Best-effort removal that never raises / 尽力删除，绝不抛异常
    if not path:
        # Callers legitimately pass "" or None when "there was no temporary file";
        # `os.remove(None)` raises TypeError, not OSError, and used to abort a whole
        # batch import from a `finally` block.
        # 调用方在"没有临时文件"时确实会传 "" 或 None；`os.remove(None)` 抛的是
        # TypeError 而非 OSError，曾从 `finally` 块里中止整批导入。
        return False
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def is_nonempty_file(path):
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


__all__ = [
    "IN_PLACE_SUFFIXES",
    "POSIX_RETRY",
    "WINDOWS_RETRY",
    "adopt_tree",
    "copy_file",
    "copy_upgrading_gif",
    "file_md5",
    "is_nonempty_file",
    "link_or_copy_file",
    "md5_of_bytes",
    "move_file",
    "remove_dir_retry",
    "remove_quietly",
    "rename_dir",
    "retry_policy",
    "unique_path",
]
