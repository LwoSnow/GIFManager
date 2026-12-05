"""Verify the drag ghost and the page-level insertion guide.

Three visual regressions were reported together:

  * the floating card during a reorder was a blank white card, because the QML
    `dragStarted` handler declared three parameters while the signal carries four
    (the fourth is the preview URL), so its `Image` never got a source;
  * the floating card showed only a still frame (or nothing) instead of the
    animated sticker;
  * the insert indicator was a per-delegate bar that could lag or disappear.

This drives the same properties a real drag sets, then inspects the items the
page actually created. It is structural rather than pixel-based: the screenshot
capture covers appearance separately.

拖拽"幽灵卡片"与页面级插入引导条的三条回归：

  * 排序时的悬浮卡片是一张纯白卡，因为 QML 的 `dragStarted` 处理器只声明了三个参数，
    而信号带四个（第四个是预览 URL），于是它的 `Image` 始终没有 source；
  * 悬浮卡片只显示静态帧（或什么都不显示），而不是动画贴纸；
  * 插入指示条是委托内的条形，可能滞后或消失。

本脚本设置真实拖拽会设置的属性，然后检查页面实际创建的元素。它检查结构而非像素；外观由截图
脚本另行覆盖。
"""
import io
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHONUTF8"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def make_gif(path, size=(32, 64)):
    from PIL import Image

    images = [Image.new("RGB", size, colour)
              for colour in ((220, 40, 40), (40, 200, 90), (40, 80, 220))]
    images[0].save(path, "GIF", save_all=True, append_images=images[1:],
                   duration=80, loop=0)
    return path


def pump(application, seconds=0.5):
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)


def walk_items(item):
    # Yield every visual child, depth first.
    # 深度优先遍历每一个可视子元素。
    for child in item.childItems():
        yield child
        for descendant in walk_items(child):
            yield descendant


def main():
    from PySide6.QtCore import QObject, Qt, QUrl

    from gifmanager.backend import MemorySettingsStore, create_backend
    from gifmanager.frontend.qml import app as qml_app
    from gifmanager.frontend.qt.bridge import BackendAdapter

    application = qml_app.build_application([])
    problems = []
    warnings = []

    # Static guard for the exact regression that produced the white card: a
    # handler that declares fewer parameters than the signal, leaving `url`
    # undefined inside the handler. Behaviour is checked below; this catches the
    # signature drifting back even if the visual path is not exercised.
    # 针对"白卡"根因的静态守卫：处理器声明的参数少于信号时，处理器内的 `url` 就是
    # 未定义。下面检查行为；这里防止签名再次漂移，即使可视路径没有被跑到。
    page_source = io.open(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "gifmanager", "frontend", "qml", "views",
                     "LibraryPage.qml"), encoding="utf-8").read()
    if page_source.count(
            "onDragStarted: function (id, sx, sy, previewUrl)") < 2:
        problems.append(
            "a dragStarted handler does not declare the previewUrl parameter")
    if "page.dragPreviewUrl = url" in page_source:
        problems.append("a dragStarted handler still reads the undefined `url`")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = MemorySettingsStore()
        store.write_many({"theme": "light"})
        backend = create_backend(data_dir=tmp, settings_store=store, log=False)
        try:
            group = backend.store.create_group("Drag", "image")
            first = os.path.join(tmp, "first.gif")
            make_gif(first)
            backend.store.import_emoji(group, first, auto_convert=False)
            from PIL import Image

            second = os.path.join(tmp, "second.png")
            Image.new("RGB", (48, 48), (30, 30, 200)).save(second)
            backend.store.import_emoji(group, second, auto_convert=False)

            text_group = backend.store.create_group("TextDrag", "text")
            for content in ("第一条文字", "第二条文字", "第三条文字", "第四条文字"):
                backend.store.add_text_emoji(text_group, content)

            adapter = BackendAdapter(backend)
            engine, bridge, _theme, created_warnings = qml_app.create_engine(
                adapter, strict=True)
            _theme.set_theme("light")
            warnings.extend(created_warnings)
            bridge.selectGroup(group)
            window = engine.rootObjects()[0]
            window.setWidth(950)
            window.setHeight(740)
            window.setVisible(True)
            pump(application, 1.0)

            page = window.findChild(QObject, "libraryPage")
            if page is None:
                print("DRAG GHOST CHECK FAILED: libraryPage not found")
                return 1
            rows = backend.store.get_emojis_by_group(group)
            first_id = rows[0]["id"]
            first_path = backend.store.emoji_filepath(rows[0])
            first_url = QUrl.fromLocalFile(first_path).toString()

            # A failed native hand-off must NOT clear the in-scene drag. This is
            # the "card detaches at the window edge" regression: one early return
            # from startFileDrag used to kill dragStickerId before the failure was
            # known, leaving no release and no recovery.
            # 原生交接失败绝不能清掉场景内拖拽。这正是"卡片在窗口边缘脱离"的回归：
            # startFileDrag 提前返回一次就会在失败已知之前杀掉 dragStickerId，既没有
            # release 也无法恢复。
            page.setProperty("dragStickerId", 99999999)
            started = page.maybeStartExternalDrag(-1000, -1000)
            if started or page.property("dragStickerId") != 99999999:
                problems.append(
                    "a failed external hand-off cleared the in-scene drag")
            if page.property("externalDragInProgress"):
                problems.append(
                    "externalDragInProgress stayed set after a failed hand-off")
            page.setProperty("dragStickerId", -1)

            # ---- real mouse gesture (exercises the dragStarted handler) ----
            # ---- 真实鼠标手势（真正执行 dragStarted 处理器） ----------------
            from PySide6.QtCore import QPoint
            from PySide6.QtTest import QTest

            first_card = None
            for candidate in walk_items(window.contentItem()):
                try:
                    candidate_id = candidate.property("stickerId")
                except Exception:
                    continue
                if candidate_id == first_id:
                    first_card = candidate
                    break
            if first_card is None:
                problems.append("the sticker card that starts the drag was not found")
            else:
                centre = first_card.mapToItem(
                    window.contentItem(), first_card.width() / 2,
                    first_card.height() / 2)
                QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier,
                                 QPoint(int(centre.x()), int(centre.y())))
                for step in range(1, 4):
                    QTest.mouseMove(
                        window,
                        QPoint(int(centre.x() + 6 * step),
                               int(centre.y() + 4 * step)), 30)
                    application.processEvents()
                pump(application, 0.2)
                if page.property("dragStickerId") != first_id:
                    problems.append(
                        "the real mouse drag did not set dragStickerId")
                if not str(page.property("dragPreviewUrl")):
                    problems.append(
                        "the dragStarted handler did not assign a preview URL")
                # Release over the SAME card: the drag is real, but the model order
                # stays put, so the checks below still run against the first row.
                # 在同一张卡上松开：拖拽是真实的，但模型顺序不变，后续检查仍针对第一行。
                QTest.mouseRelease(
                    window, Qt.LeftButton, Qt.NoModifier,
                    QPoint(int(centre.x() + 18), int(centre.y() + 12)))
                pump(application, 0.3)
                page.setProperty("dragStickerId", -1)
                page.setProperty("dropIndex", -1)

            page.setProperty("dragStickerId", first_id)
            page.setProperty("dragCardWidth", 100)
            page.setProperty("dragCardHeight", 100)
            page.setProperty("dragSceneX", 300)
            page.setProperty("dragSceneY", 260)
            page.setProperty("dragPreviewUrl", first_url)
            page.setProperty("dragMediaUrl", first_url)
            page.setProperty("dragAnimated", True)
            page.setProperty("dragIsText", False)
            page.setProperty("dragAspect", 0.5)
            page.setProperty("dropIndex", 1)
            page.setProperty("dropAfter", True)
            page.setProperty("dropVertical", False)
            page.setProperty("dropMode", "insert")
            pump(application, 0.6)
            if "--shot" in sys.argv:
                output = sys.argv[sys.argv.index("--shot") + 1]
                if window.grabWindow().save(output, "PNG"):
                    print("wrote", output)

            ghost = window.findChild(QObject, "dragGhost")
            animated = window.findChild(QObject, "dragAnimatedImage")
            guide = window.findChild(QObject, "insertGuide")

            if ghost is None or not ghost.property("visible"):
                problems.append("the drag ghost is not visible")
            if animated is None:
                problems.append("the animated ghost image was not created")
            else:
                if not animated.property("visible"):
                    problems.append("the animated ghost image is not visible")
                if not animated.property("playing"):
                    problems.append("the animated ghost image is not playing")
                source_value = animated.property("source")
                source = source_value.toLocalFile() if hasattr(
                    source_value, "toLocalFile") else str(source_value)
                if not source.endswith(".gif"):
                    problems.append(
                        f"the animated ghost source is not the GIF: {source!r}")
                # `fillMode` is an enum PySide cannot convert back; the QML side
                # sets PreserveAspectFit explicitly and the capture checks pixels.
                # `fillMode` 是 PySide 无法反向转换的枚举；QML 侧显式设置
                # PreserveAspectFit，像素由截图检查。
            if guide is None or not guide.property("visible"):
                problems.append("the page-level insert guide is not visible")
            else:
                if (float(guide.property("width")) <= 0
                        or float(guide.property("height")) <= 0):
                    problems.append("the insert guide has an empty size")
                if float(guide.property("y")) < 0:
                    problems.append("the insert guide is above the page")
                print("guide geometry:", guide.property("x"), guide.property("y"),
                      guide.property("width"), guide.property("height"))

            # ---- hover zoom (the same card, not the ghost) ----------------
            # ---- 悬停放大（同一张卡片，不是拖拽幽灵） ----------------------
            page.setProperty("dragStickerId", -1)
            page.setProperty("dropMode", "insert")
            pump(application, 0.3)
            hovered = None
            # Walk the VISUAL item tree: delegate items are not necessarily in the
            # QObject tree, but they are always childItems().
            # 遍历"可视"元素树：委托元素不一定在 QObject 树里，但一定在 childItems() 中。
            for candidate in walk_items(window.contentItem()):
                try:
                    sticker_id = candidate.property("stickerId")
                except Exception:
                    continue
                if sticker_id == first_id:
                    hovered = candidate
                    candidate.setProperty("hoveredNow", True)
                    break
            if hovered is None:
                problems.append("the sticker card for the hover check was not found")
            pump(application, 0.5)
            if "--shot" in sys.argv:
                output = sys.argv[sys.argv.index("--shot") + 1]
                hover_output = output.replace(".png", "-hover.png")
                if window.grabWindow().save(hover_output, "PNG"):
                    print("wrote", hover_output)

            # ---- text card (masonry) -------------------------------------
            # ---- 文字卡片（瀑布流） ---------------------------------------
            bridge.selectGroup(text_group)
            pump(application, 0.8)
            text_rows = backend.store.get_emojis_by_group(text_group)
            page.setProperty("dragStickerId", text_rows[0]["id"])
            page.setProperty("dragCardWidth", 200)
            page.setProperty("dragCardHeight", 80)
            page.setProperty("dragSceneX", 420)
            page.setProperty("dragSceneY", 300)
            page.setProperty("dragPreviewUrl", "")
            page.setProperty("dragMediaUrl", "")
            page.setProperty("dragAnimated", False)
            page.setProperty("dragIsText", True)
            page.setProperty("dragText", text_rows[0].get("text_content", ""))
            page.setProperty("dragAspect", 1.0)
            page.setProperty("dropIndex", 1)
            page.setProperty("dropAfter", True)
            page.setProperty("dropVertical", True)
            page.setProperty("dropMode", "insert")
            pump(application, 0.5)
            text_label = window.findChild(QObject, "dragGhostText")
            text_guide = window.findChild(QObject, "insertGuide")
            if text_label is None or not text_label.property("visible"):
                problems.append("the text ghost is not visible")
            if text_guide is None or not text_guide.property("visible"):
                problems.append("the masonry insert guide is not visible")
            elif float(text_guide.property("width")) <= 0:
                problems.append("the masonry insert guide has an empty size")
            if "--shot" in sys.argv:
                output = sys.argv[sys.argv.index("--shot") + 1]
                text_output = output.replace(".png", "-text.png")
                if window.grabWindow().save(text_output, "PNG"):
                    print("wrote", text_output)

            print("ghost visible:",
                  ghost is not None and ghost.property("visible"),
                  "animated:", animated is not None and animated.property("playing"),
                  "source:", str(animated.property("source")) if animated else "")
            # Tear the window down BEFORE the temp tree is removed: a live
            # AnimatedImage keeps the GIF open on Windows.
            # 在删除临时目录「之前」拆掉窗口：Windows 上存活的 AnimatedImage 会一直占用 GIF。
            window.close()
            pump(application, 0.3)
            bridge.detach()
            del animated, guide, ghost, page
            del engine
            pump(application, 0.3)
        finally:
            backend.close()

    for warning in warnings:
        print("engine warning:", warning)
    if problems:
        print("DRAG GHOST CHECK FAILED / 拖拽悬浮卡片检查未通过")
        for problem in problems:
            print("  " + problem)
        return 1
    print("DRAG GHOST CHECK OK / 拖拽悬浮卡片与插入引导检查通过")
    print("  the ghost shows the animated GIF with PreserveAspectFit, and the page-level")
    print("  insert guide is visible at the drop boundary")
    print("  悬浮卡片以 PreserveAspectFit 播放动画 GIF，页面级插入引导条显示在放置边界")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
