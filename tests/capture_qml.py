"""Render the QML interface to a PNG, so a layout change can be LOOKED at.

# Why this exists

The user's report was visual: "the interface is less attractive than the original". No
assertion about property values can settle that — the only way to check a spacing or
density change is to look at pixels. This renders the real interface with a real backend
into a file, so the change can be compared against the original's screenshot instead of
argued about from numbers.

It uses the ACTUAL entry point (`app.run_with` is not called, because that enters an event
loop; `create_engine` plus `QQuickWindow.grabWindow` is used instead), and the offscreen
platform so it can run in CI.

用法：
    python tests/capture_qml.py out.png [--theme dark|light] [--cards N]

# 本脚本存在的理由

用户的报告是视觉性的："界面不如原项目美观"。任何关于属性取值的断言都无法判定这件事——检查间距或
密度改动的唯一方式就是看像素。本脚本用真实后端把真实界面渲染成文件，使改动可以与原项目的截图对比，
而不是靠数字争论。

它使用"真实"入口（不调用 `app.run_with`，因为那会进入事件循环；改用 `create_engine` 加
`QQuickWindow.grabWindow`），并使用离屏平台，因此可以在 CI 中运行。
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHONUTF8"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Window size for the capture. Chosen to match the user's screenshot proportions so the
# two images can be compared side by side without rescaling.
# 截图所用的窗口尺寸。选它与用户截图的构图一致，使两张图可以不缩放地并排比较。
WINDOW_WIDTH = 950
WINDOW_HEIGHT = 740

# Card colours for the synthetic library. Deliberately distinct hues so the grid's DENSITY
# is readable in the image: uniform tiles would hide the gaps this is meant to check.
# 合成素材库的卡片颜色。刻意用不同色调，使网格的"密度"在图中可读：统一的色块会掩盖本脚本要检查的
# 间隙。
CARD_COLOURS = (
    (30, 90, 200), (200, 60, 60), (40, 160, 90), (220, 160, 40),
    (140, 70, 200), (50, 170, 190), (210, 90, 160), (110, 110, 120),
)


def make_library(store, count):
    # Put `count` synthetic stickers into a group so the grid has something to lay out.
    # 把 `count` 个合成贴纸放进一个分组，使网格有东西可排布。
    from PIL import Image

    group_id = store.create_group("Capture", "image")
    for index in range(count):
        colour = CARD_COLOURS[index % len(CARD_COLOURS)]
        path = os.path.join(tempfile.gettempdir(),
                            f"gifmanager-capture-{index}.png")
        image = Image.new("RGB", (128, 128), colour)
        # A darker inner square, so a card's bounds are visible in the capture.
        # 一个更暗的内方块，使卡片的边界在截图中可见。
        for x in range(32, 96):
            for y in range(32, 96):
                image.putpixel((x, y), tuple(max(0, c - 90) for c in colour))
        image.save(path)
        # `import_emoji` copies the file into the group's directory, which is what a real
        # import does — so the capture shows the same paths the application would.
        # `auto_convert=False` keeps the PNG a PNG; the converter is for GIF resizing and
        # is not the subject of a layout check.
        # `import_emoji` 会把文件复制进分组目录，这正是真实导入所做的——因此截图展示的是应用
        # 本身会用的那套路径。`auto_convert=False` 让 PNG 保持为 PNG；转换器是给 GIF 缩放用的，
        # 不是布局检查的主题。
        store.import_emoji(group_id, path, auto_convert=False)
    return group_id


# Sample texts of deliberately different lengths, so the masonry's per-column
# widths and adaptive heights are readable in the image.
# 刻意长短不一的示例文本，使瀑布流的每列宽度与自适应高度在图中可读。
TEXT_SAMPLES = (
    "这是一条短句",
    "这是一条比较长的文字表情，用来检查换行与列宽的适配。",
    "多行文字\n第二行\n第三行",
    "GG",
    "早上好！今天也要加油鸭！",
    "一句话表情包：把窗户擦干净再出门。",
    "长长长长长长长长长长长长长长长长长长长长长长长长长长长长长长长长长长长"
    "长长长长长长长长长长长长长长长长长长长长长长长长长长",
)


def make_text_library(store, count):
    # A TEXT group with `count` text stickers, for the masonry capture.
    # 一个含 `count` 个文字贴纸的文字分组，供瀑布流截图使用。
    group_id = store.create_group("CaptureText", "text")
    for index in range(count):
        store.add_text_emoji(group_id, TEXT_SAMPLES[index % len(TEXT_SAMPLES)])
    return group_id


def main(argv):
    output = argv[0] if argv else "capture.png"
    theme_name = "dark"
    count = 24
    as_text = False
    as_convert = False
    as_settings = False
    as_about = False
    as_search = ""
    for index, argument in enumerate(argv):
        if argument == "--theme" and index + 1 < len(argv):
            theme_name = argv[index + 1]
        if argument == "--cards" and index + 1 < len(argv):
            count = int(argv[index + 1])
        if argument == "--text":
            as_text = True
        if argument == "--convert":
            as_convert = True
        if argument == "--settings":
            as_settings = True
        if argument == "--about":
            as_settings = True
            as_about = True
        if argument == "--search" and index + 1 < len(argv):
            as_search = argv[index + 1]

    from PySide6.QtWidgets import QApplication

    from gifmanager.backend import MemorySettingsStore, create_backend
    from gifmanager.frontend.qml import app as qml_app
    from gifmanager.frontend.qt.bridge import BackendAdapter

    application = qml_app.build_application([])
    problems = []

    tmp = tempfile.mkdtemp(prefix="gifmanager-capture-")
    store = MemorySettingsStore()
    store.write_many({"theme": theme_name})
    backend = create_backend(data_dir=tmp, settings_store=store, log=False)
    try:
        if as_text:
            make_text_library(backend.store, count)
        else:
            make_library(backend.store, count)
        adapter = BackendAdapter(backend)
        engine, bridge, theme, warnings = qml_app.create_engine(adapter, strict=True)
        theme.set_theme(theme_name)
        for warning in warnings:
            print("engine warning:", warning)
            problems.append(warning)

        if as_text:
            # Select the text group through the bridge after load, so the group
            # bar's selection state matches the visible page.
            # 加载后经桥选中文字分组，使分组栏的选中状态与可见页面一致。
            for index in range(bridge.groups.rowCount()):
                model_index = bridge.groups.index(index, 0)
                if bridge.groups.data(model_index,
                                      bridge.groups.TypeRole) == "text":
                    bridge.selectGroup(bridge.groups.data(
                        model_index, bridge.groups.IdRole))
                    break
            application.processEvents()

        roots = engine.rootObjects()
        if not roots:
            print("CAPTURE FAILED: the engine produced no root object")
            return 1
        window = roots[0]
        window.setWidth(WINDOW_WIDTH)
        window.setHeight(WINDOW_HEIGHT)
        window.setVisible(True)
        if as_search:
            # Drive the search through the bridge, exactly as typing does.
            # 经桥驱动搜索，与键入完全一致。
            bridge.setKeyword(as_search)
            application.processEvents()
        # Let the grid lay out, the thumbnails decode, and the animator settle. A single
        # `processEvents` is not enough: the image provider decodes on a worker thread, so
        # cards would still be blank.
        # 让网格完成排布、缩略图完成解码、动画器稳定下来。单次 `processEvents` 不够：图像提供器在
        # 工作线程上解码，因此卡片仍会是空白。
        import time

        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            application.processEvents()
            time.sleep(0.05)

        if as_convert:
            # Open the conversion dialog by its object name. This is the only way to
            # exercise its bindings (progress text, button visibility) without a
            # human clicking the tray menu; a binding error would print an engine
            # warning and the capture would show the broken layout.
            # 通过对象名打开转换对话框。这是在不需人工点击托盘菜单的情况下验证其绑定
            #（进度文字、按钮可见性）的唯一办法；绑定错误会打印引擎警告，截图也会显示
            # 坏掉的布局。
            from PySide6.QtCore import QObject

            dialog = window.findChild(QObject, "convertDialog")
            if dialog is None:
                print("CAPTURE FAILED: convertDialog was not found")
                return 1
            dialog.setProperty("visible", True)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                application.processEvents()
                time.sleep(0.05)

        if as_settings:
            # Open the settings window on the performance category, which is where
            # the GPU rows live. This exercises the info/action delegates and the
            # dynamic "preferred GPU" choices without a human click.
            # 在"性能"分类打开设置窗口，GPU 行就在那里。这样无需人工点击即可验证信息/动作
            # 委托与动态"优先使用的 GPU"选项。
            from PySide6.QtCore import QObject

            # Settings is lazy-loaded now: activate the Loader, then wait for the
            # window object to exist before grabbing it.
            # 设置窗口现在是惰性加载：激活 Loader，等窗口对象出现后再抓取。
            loader = window.findChild(QObject, "settingsLoader")
            if loader is not None and not loader.property("active"):
                loader.setProperty("active", True)
            deadline = time.monotonic() + 2.0
            settings_window = None
            while time.monotonic() < deadline:
                application.processEvents()
                settings_window = window.findChild(QObject, "settingsWindow")
                if settings_window is not None:
                    break
                time.sleep(0.05)
            if settings_window is None:
                print("CAPTURE FAILED: settingsWindow was not found")
                return 1
            # The Loader's `onLoaded` already opens it; there is no `open()` slot
            # on the QML window itself.
            # Loader 的 `onLoaded` 已经打开它；QML 窗口本身没有 `open()` 槽。
            settings_window.setProperty("visible", True)
            application.processEvents()
            # The category index must be set AFTER `open()`: opening reloads the
            # settings model, which resets the category to the first one while the
            # navigation index stays where it was - the two disagree, and the page
            # renders the general rows.
            # 分类索引必须在 `open()` "之后"设置：打开会重载设置模型，把分类重置为第一个，
            # 而导航索引留在原处——两者不一致，页面渲染的是通用行。
            categories = settings_window.property("categoryIds")
            if hasattr(categories, "toVariant"):
                categories = categories.toVariant()
            categories = list(categories or [])
            if as_about:
                # "About" is the synthetic page appended after the schema
                # categories; selecting its index is what a nav click does.
                # "关于"是追加在 schema 分类后的合成页面；选中它的索引正是导航点击
                # 所做的事。
                settings_window.setProperty("categoryIndex",
                                            len(categories) - 1)
            elif "performance" in categories:
                settings_window.setProperty("categoryIndex",
                                            categories.index("performance"))
            # The nav CLICK is what calls `setCategory`; setting the index alone only
            # moves the highlight. Drive the model directly, as a click would.
            # 导航"点击"才会调用 `setCategory`；只设索引只会移动高亮。像点击那样直接驱动
            # 模型。
            bridge_object = settings_window.property("app")
            if bridge_object is not None and not as_about:
                model = bridge_object.property("settings")
                if model is not None and hasattr(model, "setCategory"):
                    model.setCategory("performance")
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                application.processEvents()
                time.sleep(0.05)
            if as_about:
                # Scroll the About page to its end, so the capture includes the
                # complete licence rather than only its first two visible lines.
                # 将关于页滚动到底部，使截图包含完整许可，而不是只显示前两行。
                scroll = settings_window.findChild(QObject, "aboutScroll")
                if scroll is not None:
                    scroll.setProperty(
                        "contentY",
                        max(0.0, float(scroll.property("contentHeight"))
                            - float(scroll.property("height"))))
                    deadline = time.monotonic() + 0.5
                    while time.monotonic() < deadline:
                        application.processEvents()
                        time.sleep(0.05)
            print("settings visible:", settings_window.isVisible(),
                  "size:", settings_window.width(), settings_window.height())
            window = settings_window

        pixmap = window.grabWindow()
        if pixmap.isNull():
            print("CAPTURE FAILED: grabWindow returned a null pixmap")
            return 1
        if not pixmap.save(output, "PNG"):
            print(f"CAPTURE FAILED: could not write {output}")
            return 1
        print(f"wrote {output}  {pixmap.width()}x{pixmap.height()}  theme={theme_name}  "
              f"cards={count}")

        # Report the numbers that a reader would otherwise have to measure by eye.
        # 报告读者否则必须用眼睛测量的那些数字。
        print("card size   :", bridge.cardScale, "scale ->",
              round(100 * bridge.cardScale), "px base")
        bridge.detach()
        del engine
    finally:
        backend.close()

    if problems:
        print()
        print("CAPTURE COMPLETED WITH ENGINE WARNINGS / 截图完成但有引擎警告")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
