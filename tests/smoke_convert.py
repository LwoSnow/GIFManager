"""Smoke test: the library-wide conversion service runs, reports and cancels.

What this proves that the unit tests cannot: the service converts through the Qt
event loop in small batches, so `busy`/`fraction`/`finished` behave while the loop
is turning, and `cancel()` stops between batches instead of mid-file.

本冒烟测试证明单元测试无法证明的部分：服务经 Qt 事件循环按小批转换，因此
`busy`/`fraction`/`finished` 在循环运转时行为正确，而 `cancel()` 在批与批之间停止、
不是在文件中途。
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication
from PIL import Image

from gifmanager.backend import create_backend
from gifmanager.backend.settings_store import MemorySettingsStore
from gifmanager.frontend.qml.conversion import ConversionService


def make_png(path, colour):
    Image.new("RGB", (20, 20), colour).save(path)


def pump(app, service, timeout=25.0):
    deadline = time.monotonic() + timeout
    while service.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    return not service.busy


def section(title):
    print()
    print(f"==== {title}")


def main():
    app = QApplication.instance() or QApplication([])
    if QGuiApplication.instance() is None:
        print("no GUI application")
        return 1
    problems = []

    with tempfile.TemporaryDirectory() as tmp:
        backend = create_backend(data_dir=tmp, settings_store=MemorySettingsStore(),
                                 log=False)
        group_id = backend.store.create_group("转换组", "image")
        source = os.path.join(tmp, "source.png")
        make_png(source, (200, 30, 30))
        backend.store.import_emoji(group_id, source, auto_convert=False)

        service = ConversionService(backend, batch=1)
        reports = []
        service.finished.connect(lambda report: reports.append(report))

        section("a conversion runs to completion through the event loop")
        service.start()
        print("busy after start :", service.busy)
        if not service.busy:
            problems.append("the service did not report busy after start()")
        finished = pump(app, service)
        print("finished         :", finished, reports)
        if not finished:
            problems.append("the conversion never finished")
        if not reports:
            problems.append("no finished report was emitted")
        else:
            report = reports[0]
            if report.get("reason") != "done":
                problems.append(f"the report reason is {report.get('reason')!r}")
            if report.get("converted") != 1:
                problems.append(
                    f"converted {report.get('converted')}, expected 1")
        rows = backend.store.get_emojis_by_group(group_id)
        if len(rows) != 1 or not str(rows[0]["filename"]).endswith(".gif"):
            problems.append(f"the row was not converted: {rows}")

        section("nothing left to convert reports empty")
        service.start()
        finished = pump(app, service)
        print("second report    :", reports[-1] if reports else None)
        if not finished:
            problems.append("the empty conversion never finished")
        if reports and reports[-1].get("reason") != "empty":
            problems.append(
                f"expected reason 'empty', got {reports[-1].get('reason')!r}")

        section("cancel stops before the first batch")
        source2 = os.path.join(tmp, "second.png")
        make_png(source2, (30, 200, 30))
        backend.store.import_emoji(group_id, source2, auto_convert=False)
        service.start()
        service.cancel()
        finished = pump(app, service)
        print("cancel report    :", reports[-1] if reports else None)
        if not finished:
            problems.append("the cancelled conversion never finished")
        if reports and reports[-1].get("reason") != "cancelled":
            problems.append(
                f"expected reason 'cancelled', got {reports[-1].get('reason')!r}")

        section("shutdown")
        service.shutdown()
        backend.close()

    print()
    if problems:
        print("CONVERT CHECK FAILED / 转换检查未通过")
        for problem in problems:
            print("  -", problem)
        return 1
    print("CONVERT CHECK OK / 转换检查通过")
    print("  the service converts in batches, reports, and cancels between them")
    print("  服务按批转换、如实报告，并在批之间响应取消")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
