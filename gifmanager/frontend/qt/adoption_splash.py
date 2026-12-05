"""A small progress window shown while a 1.0.6 library is adopted.

The adoption happens BEFORE the main window exists, and on a large library it can
take seconds even with hard links (a cross-volume fallback can take minutes). A
silent wait there reads as a hung application, which is exactly what the original
first-run complaint was about - so the front-end shows this window and pumps the
event loop from the progress callback.

It is a Qt Widgets window on purpose: the QML engine is not created until after the
backend (the backend supplies the language and theme), and a splash that waits for
both could not report the migration that must happen before them.

在接收 1.0.6 素材库期间显示的小进度窗口。

接收发生在主窗口存在"之前"，而在大素材库上即使有硬链接也要数秒（跨卷回退可能要数分钟）。
那段静默等待看起来就是程序卡死，这正是最初首次运行抱怨的内容——因此前端显示本窗口，并由
进度回调驱动事件循环。

它刻意是 Qt Widgets 窗口：QML 引擎要到后端之后才创建（后端提供语言与主题），而一个等待
两者的启动画面无法报告必须先于它们发生的迁移。
"""
import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QLabel, QProgressBar, QPushButton,
                               QVBoxLayout, QWidget)

from gifmanager.core import lang

log = logging.getLogger("GIFManager")

# Below this many files the migration is over before the window could paint; a
# flash is worse than no splash.
# 文件数低于此值时迁移会在窗口来得及绘制之前结束；闪一下比不显示更糟。
MIN_FILES_FOR_SPLASH = 200


class AdoptionSplash(QWidget):
    def __init__(self, total, on_cancel=None):
        super().__init__(None,
                         Qt.Tool | Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint)
        # Never steal focus: the migration is not a task the user can interact with.
        # 绝不抢焦点：迁移不是用户可交互的任务。
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setObjectName("adoptionSplash")
        self._total = max(1, int(total))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        self._label = QLabel(lang.tr("adopting_library"), self)
        self._label.setWordWrap(True)
        layout.addWidget(self._label)

        self._bar = QProgressBar(self)
        self._bar.setRange(0, self._total)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(8)
        layout.addWidget(self._bar)

        self._detail = QLabel("", self)
        self._detail.setObjectName("adoptionDetail")
        layout.addWidget(self._detail)

        # Cancel is safe because the migration copies the database LAST: the
        # files this run created are removed and the next start retries.
        # 取消是安全的，因为迁移最后才复制数据库：本次创建的文件会被删除，下次启动重试。
        self._cancel_button = QPushButton(lang.tr("adoption_cancel"), self)
        self._cancel_button.setObjectName("adoptionCancel")
        self._cancel_button.clicked.connect(
            lambda: self._request_cancel(on_cancel))
        layout.addWidget(self._cancel_button)

        self.resize(400, 108)
        self._center()
        self.show()
        self.raise_()

    def _center(self):
        screen = self.screen()
        if screen is None:
            return
        available = screen.availableGeometry()
        self.move(available.center().x() - self.width() // 2,
                  available.center().y() - self.height() // 2)

    def set_progress(self, done, total):
        total = max(1, int(total))
        if total != self._total:
            self._total = total
            self._bar.setRange(0, total)
        self._bar.setValue(max(0, min(total, int(done))))
        self._detail.setText(f"{int(done)} / {total}")

    def _request_cancel(self, on_cancel):
        self._cancel_button.setEnabled(False)
        self._cancel_button.setText(lang.tr("adoption_cancelling"))
        self._label.setText(lang.tr("adoption_cancelling"))
        if on_cancel is not None:
            try:
                on_cancel()
            except Exception:
                log.exception("adoption splash: the cancel callback failed")

    def close_splash(self):
        self.close()


__all__ = ["AdoptionSplash", "MIN_FILES_FOR_SPLASH"]
