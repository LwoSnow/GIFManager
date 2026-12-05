"""Verify that clicking outside a focused text field ends its focus.

# Why this needs a synthetic press

The behaviour lives in an application event filter, so it fires before the clicked item handles
anything -
which means a test cannot reach it through a button's `onClicked` or a focus property alone. It
has to build
the same `QMouseEvent` Qt would deliver and hand it to the window.

Three facts are asserted:

  * a press INSIDE the field keeps focus (otherwise the rule would make the field unusable);
  * a press elsewhere in the window clears it;
  * both happen WITHOUT the click being swallowed, i.e. the event's default handling still runs.
"""
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHONUTF8"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    from PIL import Image
    from PySide6.QtCore import QEvent, QObject, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    from gifmanager.backend import MemorySettingsStore, create_backend
    from gifmanager.frontend.qml import app as qml_app
    from gifmanager.frontend.qt.bridge import BackendAdapter

    application = qml_app.build_application([])
    problems = []
    tmp = tempfile.mkdtemp(prefix="gm-focus-")
    backend = create_backend(data_dir=tmp, settings_store=MemorySettingsStore(),
                             log=False)
    try:
        # A couple of stickers, so the grid has a body to click on.
        # 放几张贴纸，使网格有一块可以点击的区域。
        group = backend.store.create_group("Probe", "image")
        for index in range(4):
            path = os.path.join(tmp, f"focus-{index}.png")
            Image.new("RGB", (64, 64), (40 + index * 30, 90, 160)).save(path)
            backend.store.import_emoji(group, path, auto_convert=False)

        engine, bridge, theme, warnings = qml_app.create_engine(
            BackendAdapter(backend), strict=True)
        theme.set_theme("dark")
        window = engine.rootObjects()[0]
        window.setWidth(900)
        window.setHeight(700)
        window.setVisible(True)

        def pump(seconds):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                application.processEvents()
                time.sleep(0.008)

        pump(1.2)

        field = window.findChild(QObject, "searchField")
        print("search field found :", field is not None)
        if field is None:
            print("FOCUS CHECK FAILED: the search field was not found")
            return 1

        def press_at(x, y):
            # A REAL press for the window: this is what the application filter sees before any
            # item does.
            # 交给窗口的一次"真实"按下：应用级过滤器在任何元素之前看到的就是它。
            position = QPointF(x, y)
            global_position = QPointF(window.x() + x, window.y() + y)
            event = QMouseEvent(QEvent.Type.MouseButtonPress, position,
                                global_position, Qt.LeftButton, Qt.LeftButton,
                                Qt.NoModifier)
            QApplication.sendEvent(window, event)
            pump(0.15)
            return event

        # ---- 1. focus the field, then press INSIDE it ----------------------
        # ---- 1. 聚焦字段，然后在"其内部"按下 ------------------------------
        field.forceActiveFocus()
        pump(0.3)
        inside = field.mapToScene(QPointF(field.width() * 0.5, field.height() * 0.5))
        focused_after_inside = None
        if not bridge._active_text_editor():
            problems.append("the field did not take text focus to begin with")
        press_at(inside.x(), inside.y())
        if bridge._active_text_editor():
            print("press inside  : focus kept")
        else:
            problems.append("a press inside the field dropped its focus")

        # ---- 2. press well outside it --------------------------------------
        # ---- 2. 在其外部远处按下 -------------------------------------------
        field.forceActiveFocus()
        pump(0.2)
        if not bridge._active_text_editor():
            problems.append("the field lost focus before the outside press")
        # Press somewhere else in the window. The point does not have to be over a card:
        #
        # `isAccepted()` is NOT asserted any more, because a synthetic `QMouseEvent` stops at
        # the window
        # under the offscreen platform and never reaches QML's delivery, so the flag reports
        # "did an item
        # grab it", not "did the filter interfere". Page dragging is also disabled on purpose
        # (`interactive: false`), so a blank press is legitimately unhandled. What must hold is
        # that the
        # filter runs and does not consume the press - asserted below.
        # 在窗口内的其他位置按下。该点不必在卡片上：
        #
        # 不再断言 `isAccepted()`，因为合成的 `QMouseEvent` 在离屏平台下止步于窗口、不会进入 QML 的投递，
        # 该标志只说明"是否有元素抓取了它"，而不说明"过滤器是否干扰"。整页拖动也是故意禁用的
        # （`interactive: false`），所以空白处的按下本来就无人处理。必须成立的是：过滤器会运行，且不吞掉
        # 这次按下——即下面的断言。
        outside = window.contentItem().width() * 0.5, window.height() * 0.72
        event = press_at(outside[0], outside[1])
        still_focused = bridge._active_text_editor()
        print("press outside : focus cleared =", not still_focused,
              "| event accepted =", event.isAccepted())
        if still_focused:
            problems.append("a press outside the field left it focused")
        # Ask the FILTER, not Qt's accept flag.
        #
        # `isAccepted()` says whether some item grabbed the press, and a synthetic
        # `QMouseEvent` stops
        # at the window under the offscreen platform - it never travels into QML's delivery, so
        # no item
        # can grab it and the flag stays False whether or not the filter interfered. The
        # property that
        # matters is "the filter does not consume the press", asserted directly.
        # 直接问"过滤器"，而不是 Qt 的接受标志。
        #
        # `isAccepted()` 表示是否有元素抓取了这次按下；而合成的 `QMouseEvent` 在离屏平台下止步于窗口，
        # 根本不会进入 QML 的投递，因此无论过滤器是否干扰，标志都是 False。真正要证明的性质是"过滤器不
        # 吞掉按下"，这里直接断言它。
        filter_consumed = bridge._focus_clear_filter.eventFilter(window, event)
        print("filter consumed:", filter_consumed)
        if filter_consumed:
            problems.append("the focus filter consumed the outside press")

        print("engine warnings:", len(warnings))
        for warning in warnings:
            if "Unable" in warning or "ReferenceError" in warning:
                problems.append(f"engine warning: {warning}")

        bridge.detach()
        del engine
    finally:
        backend.close()

    print()
    if problems:
        print("FOCUS CHECK FAILED / 焦点检查未通过")
        for problem in problems:
            print("  " + problem)
        return 1
    print("FOCUS CHECK OK / 焦点检查通过")
    print("  a click inside the focused field keeps it, a click outside ends it, "
          "and the click is not eaten")
    print("  点在聚焦字段内保持焦点、点在外面结束焦点，且点击没有被吞掉")
    return 0


if __name__ == "__main__":
    import os as _os

    _status = main()
    sys.stdout.flush()
    sys.stderr.flush()
    _os._exit(_status)
