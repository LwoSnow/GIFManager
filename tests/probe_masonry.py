"""Verify text-group cards are instantiated only near the viewport.

The masonry used to create one `StickerCard` per text sticker through nested
`Repeater`s. A group of a few thousand text stickers therefore built a few
thousand QML trees before the first scroll, even though only a screenful is
visible. The slots are now cheap items with a `Loader`; this drives a large
group, counts materialised cards, scrolls to the bottom, and counts again.

文字分组过去通过嵌套 `Repeater` 为每张文字贴纸创建一个 `StickerCard`，几千张就会在
首次滚动之前建好几千棵 QML 树。现在槽位是轻量 Item，卡片由 `Loader` 按视口实例化；
本脚本构造大分组、统计实际物化的卡片数、滚到底部再统计一次。
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHONUTF8"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def walk(item):
    for child in item.childItems():
        yield child
        for descendant in walk(child):
            yield descendant


def card_count(window):
    return sum(1 for item in walk(window.contentItem())
               if "StickerCard" in item.metaObject().className())


def pump(application, seconds=0.5):
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)


def main():
    from PySide6.QtCore import QObject

    from gifmanager.backend import MemorySettingsStore, create_backend
    from gifmanager.frontend.qml import app as qml_app
    from gifmanager.frontend.qt.bridge import BackendAdapter

    application = qml_app.build_application([])
    problems = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        backend = create_backend(data_dir=tmp, settings_store=MemorySettingsStore(),
                                 log=False)
        try:
            group = backend.store.create_group("ManyText", "text")
            for index in range(160):
                backend.store.add_text_emoji(
                    group, f"文字贴纸 {index}\n" + "这是一段用于测量瀑布流高度的文字。" * 2)
            adapter = BackendAdapter(backend)
            engine, bridge, _theme, warnings = qml_app.create_engine(adapter, strict=True)
            problems.extend(warnings)
            bridge.selectGroup(group)
            window = engine.rootObjects()[0]
            window.setWidth(950)
            window.setHeight(740)
            window.setVisible(True)
            pump(application, 2.0)

            page = window.findChild(QObject, "libraryPage")
            masonry = window.findChild(QObject, "textMasonry")
            if page is None or masonry is None:
                print("MASONRY CHECK FAILED: page or masonry not found")
                return 1
            loaded = card_count(window)
            print("loaded cards at top :", loaded)
            if loaded >= 160:
                problems.append("every text card was instantiated at startup")
            if loaded < 4:
                problems.append("no text cards were instantiated")

            # Scroll to the bottom: the window must materialise the last rows and
            # release the first ones, not keep everything forever.
            # 滚到底部：必须物化最后几行并释放最早的行，而不是永久保留全部。
            masonry.setProperty(
                "contentY", max(0.0, float(masonry.property("contentHeight"))
                                - float(masonry.property("height"))))
            pump(application, 1.5)
            at_bottom = card_count(window)
            print("loaded cards at bottom:", at_bottom)
            if at_bottom >= 160:
                problems.append("scrolling to the bottom materialised every card")
            if at_bottom < 4:
                problems.append("scrolling to the bottom left no cards")

            bridge.detach()
            del engine
        finally:
            backend.close()

    if problems:
        print("MASONRY CHECK FAILED / 瀑布流惰性实例化检查未通过")
        for problem in problems:
            print("  " + str(problem))
        return 1
    print("MASONRY CHECK OK / 瀑布流惰性实例化检查通过")
    print("  slots are cheap items; only cards near the viewport are built, and")
    print("  scrolling to the bottom releases the first rows")
    print("  槽位是轻量 Item，只有视口附近的卡片被创建；滚到底部会释放最早的行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
