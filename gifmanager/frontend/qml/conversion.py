"""Library-wide GIF conversion, one small batch per event-loop turn.

A full conversion re-encodes every non-GIF image and downscales oversized GIFs,
which on a real library takes minutes. Running `Store.convert_library_to_gif` from
the GUI thread would freeze the window for that whole time, so this service drives
the smaller core methods instead:

* the plan is scanned ONE group per turn (`conversion_plan`);
* the files are converted in small batches (`convert_rows_to_gif`, which still uses
  the store's worker pool inside a batch);
* between batches the event loop runs, so the window paints, the tray responds and
  the cancel button is reachable.

The service owns no threads of its own: the blocking part of a batch is the
conversion pool inside the store, and the database writes stay on the caller's
thread, which is what SQLite's single connection requires.

全库 GIF 转换，每轮事件循环处理一小批。

完整转换会重新编码所有非 GIF 图片并压缩超大 GIF，在真实素材库上要花数分钟。在 GUI 线程里
直接跑 `Store.convert_library_to_gif` 会让窗口冻结全程，因此本服务改为驱动更小的核心方法：

* 计划按"每轮一个分组"扫描（`conversion_plan`）；
* 文件按小批转换（`convert_rows_to_gif`，批内仍使用存储层的工作线程池）；
* 批与批之间事件循环得以运行，于是窗口能重绘、托盘能响应、取消按钮点得到。

服务本身不持有线程：一批里阻塞的部分是存储层内部的转换线程池，而数据库写入留在调用方线程，
这正是 SQLite 单连接所要求的。
"""
import logging
import os

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

log = logging.getLogger("GIFManager")

# Files per turn. Small enough that one batch is a fraction of a second even when a
# GIF needs ffmpeg, large enough that the pool (and its parallel win) is worth using.
# 每轮的文件数。小到即使某个 GIF 需要 ffmpeg，一批也只占零点几秒；大到值得使用线程池
# （及其并行收益）。
DEFAULT_BATCH = 8


class ConversionService(QObject):
    # Emitted whenever any exposed property changes / 任何暴露属性变化时发出
    changed = Signal()
    # Emitted once at the end: {"reason", "converted", "failed", "deduped", "groups"}
    # 结束时发出一次：{"reason", "converted", "failed", "deduped", "groups"}
    finished = Signal(dict)

    def __init__(self, backend, parent=None, batch=DEFAULT_BATCH):
        super().__init__(parent)
        self._backend = backend
        self._batch = max(1, int(batch))
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._step)
        self._busy = False
        self._cancel = False
        self._groups = []
        self._group_index = 0
        self._groups_finished = 0
        self._plan = []
        self._converted = 0
        self._failed = 0
        self._deduped = 0

    # ---- exposed state / 暴露的状态 -------------------------------------

    @Property(bool, notify=changed)
    def busy(self):
        return self._busy

    @Property(int, notify=changed)
    def converted(self):
        return self._converted

    @Property(int, notify=changed)
    def failed(self):
        return self._failed

    @Property(int, notify=changed)
    def deduped(self):
        return self._deduped

    @Property(int, notify=changed)
    def groupCount(self):
        return len(self._groups)

    @Property(int, notify=changed)
    def groupsFinished(self):
        return self._groups_finished

    @Property(float, notify=changed)
    def fraction(self):
        # Group-level progress. A file-level total is only known after scanning the
        # whole library, and scanning it upfront is the very freeze this service
        # exists to avoid; the group counter is known from the start and moves.
        # 分组级进度。文件总数只有在扫描完整库后才知道，而预先扫描正是本服务要避免的
        # 冻结；分组计数从一开始就已知，并且会推进。
        if not self._groups:
            return 1.0 if not self._busy else 0.0
        return min(1.0, self._groups_finished / float(len(self._groups)))

    # ---- control / 控制 -------------------------------------------------

    @Slot()
    def start(self):
        if self._busy:
            return
        groups = self._backend.store.get_all_groups()
        # "All" is a VIEW, not a folder: it has `type='image'` but no files of its own, so
        # including it inflated the group count (and the progress denominator) by one while
        # contributing nothing. The default group IS real and stays.
        # "全部"是"视图"而不是文件夹：它带 `type='image'` 却没有自己的文件，把它算进来会让
        # 分组数（以及进度分母）多一个、而贡献为零。默认分组是真实存在的，保留。
        all_id = self._backend.store._all_group_id()
        self._groups = [int(group["id"]) for group in groups
                        if group.get("type") == "image"
                        and int(group["id"]) != all_id]
        self._group_index = 0
        self._groups_finished = 0
        self._plan = []
        self._converted = 0
        self._failed = 0
        self._deduped = 0
        self._cancel = False
        self._busy = True
        log.info("convert: starting a library conversion (%d group(s))",
                 len(self._groups))
        self.changed.emit()
        if not self._groups:
            self._finish("empty")
            return
        self._timer.start()

    @Slot()
    def cancel(self):
        if self._busy:
            # The flag is checked between batches: the current batch (at most
            # `DEFAULT_BATCH` files) finishes, then the service reports and stops.
            # 标志在批与批之间检查：当前批次（最多 `DEFAULT_BATCH` 个文件）完成，然后
            # 服务报告并停止。
            self._cancel = True
            log.info("convert: cancellation requested")

    def shutdown(self, timeout_ms=0):
        # No thread to join; stopping the timer is enough. `timeout_ms` is accepted
        # because callers pass one to every service uniformly.
        # 没有线程需要 join，停掉定时器即可。接受 `timeout_ms` 是因为调用方对所有服务都
        # 统一传它。
        self._timer.stop()
        self._busy = False
        self._cancel = False
        return True

    # ---- steps / 步骤 ----------------------------------------------------

    def _step(self):
        if not self._busy:
            return
        if self._cancel:
            self._finish("cancelled")
            return
        if not self._plan:
            self._fill_plan()
        if not self._plan:
            self._finish("done")
            return
        batch = self._plan[:self._batch]
        self._plan = self._plan[self._batch:]
        # Explicit worker count: `convert_rows_to_gif(workers=None)` runs the
        # conversion SERIALLY on the calling (GUI) thread, so the batch comments that
        # promise "the store's conversion pool" were describing a pool that was never
        # used. One 60-frame 800x800 GIF takes ~1.9 s to downscale; eight of them in a
        # row is a eight-second freeze with the cancel button unreachable.
        # 显式的线程数：`convert_rows_to_gif(workers=None)` 会在调用线程（GUI 线程）上
        # "串行"转换，因此那些声称"存储层转换线程池"的注释描述的是一个从未被使用的线程池。
        # 一个 60 帧 800x800 的 GIF 降采样约 1.9 秒；连续八个就是八秒冻结，取消按钮也点不到。
        workers = max(2, min(8, os.cpu_count() or 2))
        try:
            converted, failed, deduped = \
                self._backend.store.convert_rows_to_gif(batch, workers=workers)
        except Exception:
            # A failed batch must not end the whole run: the remaining groups are
            # still worth converting, and the count belongs in the summary.
            # 失败的批次不得终结整次运行：其余分组仍值得转换，失败数应进入汇总。
            log.exception("convert: a batch of %d file(s) failed", len(batch))
            converted, failed, deduped = 0, len(batch), 0
        self._converted += converted
        self._failed += failed
        self._deduped += deduped
        if not self._plan:
            self._groups_finished += 1
        self.changed.emit()
        self._timer.start()

    def _fill_plan(self):
        while not self._plan and self._group_index < len(self._groups):
            group_id = self._groups[self._group_index]
            self._group_index += 1
            try:
                self._plan = self._backend.store.conversion_plan(group_id)
            except Exception:
                log.exception("convert: cannot scan group %s", group_id)
                self._plan = []
            if not self._plan:
                self._groups_finished += 1

    def _finish(self, reason):
        self._timer.stop()
        self._busy = False
        self._plan = []
        if reason == "done":
            self._groups_finished = len(self._groups)
            # "done" with zero work is not a completion the user needs a summary
            # for; it is "there was nothing to do", and saying it that way is more
            # honest than a 0/0/0 report.
            # 零工作量的 "done" 不是用户需要摘要的完成，而是"没有可做的事"；这样表述
            # 比一份 0/0/0 的报告更诚实。
            if not self._converted and not self._failed and not self._deduped:
                reason = "empty"
        self.changed.emit()
        report = {
            "reason": reason,
            "converted": self._converted,
            "failed": self._failed,
            "deduped": self._deduped,
            "groups": len(self._groups),
        }
        log.info("convert: %s (%s)", reason, report)
        self.finished.emit(report)


__all__ = ["DEFAULT_BATCH", "ConversionService"]
