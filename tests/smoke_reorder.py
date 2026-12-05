"""Verify drag-reorder: insert really moves, swap really exchanges, and blank space is recognised.

# The bug this covers

`set_emoji_column` used to renumber only the rows the user had already placed (`user_sorted =
1`) and leave
every other row at its old `sort_order`. A card dragged onto a fresh library - where nothing is
user-sorted -
was therefore inserted into an EMPTY list, clamped to index 0, and frequently ended up exactly
where it
already was: the drag did nothing. That is the reported "insert sometimes has no effect".

# What is asserted

* insert at the start, the middle and the end of a column actually changes the order, with every
row
    unplaced beforehand;
  * swap exchanges the two cards' positions;
* `cardAt` reports a card where one is drawn and blank space in the gap strip and below the last
row;
  * the arrange menu is the BLANK-space menu, not an entry on the group tab menu.
"""
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHONUTF8"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _walk(root):
    # Every visual item under `root`, each once: `childItems()` for the item tree, `children()`
    # for the
    # QObjects QML parents separately.
    # `root` 下的每个可视元素各一次：`childItems()` 走元素树，`children()` 走 QML 另外挂的 QObject。
    seen = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node is None or any(node is other for other in seen):
            continue
        seen.append(node)
        child_items = getattr(node, "childItems", None)
        if callable(child_items):
            try:
                stack.extend(child_items())
            except RuntimeError:
                pass
        stack.extend(node.children())
    return seen


def order_of(store, group_id):
    # Model order, which is the order the user sees: (column, position within column).
    # 模型顺序，也就是用户看到的顺序：（列, 列内位置）。
    return [row["id"] for row in store.get_emojis_by_group(group_id)]


def main():
    from PySide6.QtCore import QObject, QPoint, Qt
    from PySide6.QtTest import QTest

    problems = []
    from gifmanager.backend import MemorySettingsStore, create_backend

    tmp = tempfile.mkdtemp(prefix="gm-reorder-")
    backend = create_backend(data_dir=tmp, settings_store=MemorySettingsStore(),
                             log=False)
    try:
        from PIL import Image

        group = backend.store.create_group("Order", "image")
        ids = []
        for index in range(6):
            path = os.path.join(tmp, f"order-{index}.png")
            Image.new("RGB", (32, 32), (30 * index, 90, 160)).save(path)
            backend.store.import_emoji(group, path, auto_convert=False)
        ids = order_of(backend.store, group)
        print("initial order :", ids)
        if len(ids) != 6:
            print("REORDER CHECK FAILED: the library was not seeded")
            return 1

        # Every row is unplaced (`user_sorted = 0`) - the state in which the old insert did nothing.
        # 每一行都未放置（`user_sorted = 0`）——正是旧插入"什么也没做"的状态。
        unplaced = [row["user_sorted"] for row in backend.store.get_emojis_by_group(group)]
        print("user_sorted   :", unplaced)

        def insert(card, target, offset, expected_index, label):
            before = order_of(backend.store, group)
            backend.store.set_emoji_column(card, 0, expected_index + offset)
            after = order_of(backend.store, group)
            moved = before.index(card) != after.index(card)
            place = after.index(card)
            print(f"{label:22} {before} -> {after} (at {place})")
            if not moved:
                problems.append(f"{label}: the card did not move")
            if place != expected_index:
                problems.append(f"{label}: expected index {expected_index}, got {place}")

        # Move the LAST card to the front.
        # 把最后一张移到最前。
        insert(ids[5], ids[0], 0, 0, "insert at the front")

        # Move the FIRST card into the middle (index 3 of the current order).
        # 把当前第一张移到中间。
        current = order_of(backend.store, group)
        insert(current[0], current[3], 0, 3, "insert into middle")

        # Move a card to the very end.
        # 把一张卡移到最末。
        current = order_of(backend.store, group)
        insert(current[1], current[5], 1, 5, "insert at the end")

        # ---- swap ---------------------------------------------------------
        # ---- 交换 ---------------------------------------------------------
        current = order_of(backend.store, group)
        first, last = current[0], current[-1]
        swapped = backend.store.swap_emoji_columns(first, last)
        current_after = order_of(backend.store, group)
        rows_after_swap = current_after
        print("swap          :", first, "<->", last, "->", current_after)
        if not swapped:
            problems.append("swap reported failure")
        if current_after[0] != last or current_after[-1] != first:
            problems.append(f"swap did not exchange the two ends: {current_after}")

        # ---- the QML side: blank-space detection and the arrange menu -----
        # ---- QML 侧：空白判定与整理菜单 -----------------------------------
        from PySide6.QtCore import QObject
        from PySide6.QtWidgets import QApplication

        from gifmanager.frontend.qml import app as qml_app
        from gifmanager.frontend.qt.bridge import BackendAdapter

        # Enough cards that the grid has a scroll range at 900x700 (a short library is already
        # at the top,
        # so a reorder could not demonstrate anything).
        # 卡片的数量要足够让 900x700 的网格有滚动范围（短素材库本来就停在顶部，重排无法演示任何东西）。
        for index in range(120):
            # A DIFFERENT colour each time: identical images are deduplicated by content hash,
            # and the
            # first attempt to bulk the library up added exactly one card.
            # 每张颜色不同：完全相同的图片会按内容哈希去重，第一次"补量"因此只加进了一张卡片。
            path = os.path.join(tmp, f"scroll-{index}.png")
            Image.new("RGB", (32, 32), (index, 90, 160)).save(path)
            backend.store.import_emoji(group, path, auto_convert=False)

        application = QApplication.instance() or QApplication([])
        adapter = BackendAdapter(backend)
        engine, bridge, theme, warnings = qml_app.create_engine(adapter, strict=True)
        try:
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

            pump(1.5)
            # The engine opens on the "All" view, where reordering is DISABLED in the app
            # (`canReorder`)
            # because "a position" does not exist across groups. The test drives the slots
            # directly, so it
            # has to select the concrete group the same way a user would.
            # 引擎打开时处于"全部"视图，而在应用里重排是"禁用"的（`canReorder`），因为跨分组不存在
            # "位置"。测试直接驱动槽，因此必须像用户那样先选中具体分组。
            bridge.selectGroup(group)
            pump(0.6)
            page = window.findChild(QObject, "libraryPage")
            blank_menu = window.findChild(QObject, "blankMenu")
            print("page found    :", page is not None)
            print("blankMenu     :", blank_menu is not None)
            if page is None:
                problems.append("the library page was not found")
            if blank_menu is None:
                problems.append("the blank-space arrange menu does not exist")

            if page is not None:
                content = window.contentItem()
                grid = window.findChild(QObject, "stickerGrid")
                cards = [child for child in _walk(window)
                         if "StickerCard" in child.metaObject().className()]
                print("cards         :", len(cards))
                if not cards:
                    problems.append("no cards were built, so the hit test cannot be checked")
                else:
                    card = cards[0]
                    centre = card.mapToItem(content, card.property("width") / 2,
                                            card.property("height") / 2)
                    over_card = page.cardAt(centre.x(), centre.y())
                    # The GAP between two cards is blank space - the case the gesture exists
                    # for, and the
                    # only blank point guaranteed to be on screen once the grid is full of cards.
                    # 两张卡片之间的"间隙"就是空白——这正是该手势存在的理由，也是网格铺满卡片后唯一保证在屏幕
                    # 上的空白点。
                    gap_point = grid.mapToItem(
                        content,
                        page.property("gridMargin")
                        + page.property("cardSize") * page.property("app")
                          .property("cardScale")
                        + page.property("cardGap") / 2,
                        page.property("gridMargin") + 4)
                    over_blank = page.cardAt(gap_point.x(), gap_point.y())
                    # The name strip below the picture is blank for the arrange
                    # gesture too; otherwise a full page of stickers still has
                    # almost nowhere to right-click.
                    # 图片下方的名称条对整理手势而言也是空白；否则整页表情包仍然几乎无处
                    # 可右键。
                    body_height = page.property("cardSize") * page.property("app") \
                        .property("cardScale")
                    name_point = grid.mapToItem(
                        content,
                        page.property("gridMargin") + body_height / 2,
                        page.property("gridMargin") + body_height
                        + page.property("nameHeight") / 2)
                    over_name = page.cardAt(name_point.x(), name_point.y())
                    print("cardAt(card)  :", over_card, "| cardAt(blank):", over_blank,
                          "| cardAt(name):", over_name)
                    if not over_card:
                        problems.append("a point over a card was reported as blank space")
                    if over_blank:
                        problems.append("a point in blank space was reported as a card")
                    if over_name:
                        problems.append(
                            "the name strip below a card was reported as a card")
                    if not page.blankMenuAllowed(name_point.x(), name_point.y()):
                        problems.append(
                            "the arrange menu is not allowed on the name strip")
                    # Delivery, not just the predicate: a real right-click on the
                    # name strip must actually open the arrange menu.
                    # 投递而非仅判定：在名称条上真实右键必须真的打开整理菜单。
                    QTest.mouseClick(
                        window, Qt.RightButton, Qt.NoModifier,
                        QPoint(int(name_point.x()), int(name_point.y())))
                    pump(0.4)
                    if not blank_menu.property("visible"):
                        problems.append(
                            "right-clicking the name strip did not open the arrange menu")
                    blank_menu.setProperty("visible", False)
                    pump(0.2)

                # ---- the insert/swap RULE, at known coordinates -----------------
                # ---- 插入/交换规则，在已知坐标上 -------------------------------
                if grid is not None and cards:
                    cell_w = grid.property("cellWidth")
                    cell_h = grid.property("cellHeight")
                    card_w = cell_w - page.property("cardGap")
                    card_h = cell_h - page.property("cardGap")
                    margin = page.property("gridMargin")
                    count = page.property("app").property("stickers").property("count")

                    def scene_point(x, y):
                        # Viewport coordinates to window content coordinates.
                        # 视口坐标转窗口内容坐标。
                        point = grid.mapToItem(content, x, y)
                        return point.x(), point.y()

                    def hit(x, y):
                        sx, sy = scene_point(x, y)
                        # Something must be in flight, or the page has no drop target at all.
                        # 必须有"正在拖动"的对象，否则页面根本没有放置目标。
                        page.setProperty("dragStickerId", cards[0].property("stickerId"))
                        page.updateDropTarget(sx, sy)
                        result = (page.property("dropMode"), page.property("dropIndex"),
                                  page.property("dropAfter"),
                                  page.property("dropVertical"))
                        page.setProperty("dragStickerId", -1)
                        return result

                    row0_y = margin + card_h / 2
                    centre = hit(margin + card_w / 2, row0_y)
                    left = hit(margin + card_w * 0.05, row0_y)
                    right = hit(margin + card_w * 0.95, row0_y)
                    above = hit(margin + card_w / 2, margin + cell_h * 0.05)
                    under = hit(margin + card_w / 2, margin + cell_h * 0.95)
                    below = hit(margin + card_w / 2,
                                margin + cell_h * (count // 2 + 1) + 8)
                    print("hit centre    :", centre)
                    print("hit left      :", left)
                    print("hit right     :", right)
                    print("hit above     :", above)
                    print("hit under     :", under)
                    print("hit below end :", below)
                    if centre[0] != "swap" or centre[1] != 0:
                        problems.append(
                            f"a card centre should swap the first card, got {centre}")
                    if left[0] != "insert" or left[1] != 0 or left[2] is not False:
                        problems.append(f"the leading edge should insert BEFORE card 0, got {left}")
                    if right[0] != "insert" or right[1] != 0 or right[2] is not True:
                        problems.append(
                            f"the trailing edge should insert AFTER card 0, got {right}")
                    # A top/bottom edge must report a VERTICAL insert, or the marker is drawn
                    # on the wrong
                    # axis and the gesture looks like it did nothing.
                    # 上下边缘必须报告"竖直"插入，否则标记会画在错误的轴上、手势看起来没生效。
                    if above[0] != "insert" or above[2] is not False or above[3] is not True:
                        problems.append(
                            f"the top edge should insert vertically before, got {above}")
                    if under[0] != "insert" or under[2] is not True or under[3] is not True:
                        problems.append(
                            f"the bottom edge should insert vertically after, got {under}")
                    if below[0] != "insert" or below[1] != count - 1 or below[2] is not True:
                        problems.append(f"past the last card should insert at the end, got {below}")

                    # A vertical edge must insert INTO THE TARGET'S COLUMN, not one
                    # slot later in the row-major list. The old bridge did the latter,
                    # so "below card 0" landed in the next column of the same row.
                    # 纵向边缘必须插入"目标所在列"，而不是行主序列表的下一格。旧桥做的是
                    # 后者，于是"卡片 0 下方"落到了同一行的下一列。
                    if page.property("allView") is not True and count >= 2:
                        target_row = page.property("app").property(
                            "stickers").row(0)
                        dragged_row = page.property("app").property(
                            "stickers").row(count - 1)
                        target_id = target_row["id"]
                        dragged_id = dragged_row["id"]
                        page.setProperty("dragStickerId", dragged_id)
                        page.setProperty("dropIndex", 0)
                        page.setProperty("dropAfter", True)
                        page.setProperty("dropVertical", True)
                        page.setProperty("dropMode", "insert")
                        page.finishDrag()
                        target_now = backend.store.get_emoji(target_id)
                        dragged_now = backend.store.get_emoji(dragged_id)
                        print("vertical insert: target col/order",
                              target_now["col_index"], target_now["sort_order"],
                              "dragged col/order",
                              dragged_now["col_index"], dragged_now["sort_order"])
                        if dragged_now["col_index"] != target_now["col_index"]:
                            problems.append(
                                "a vertical insert did not stay in the target column")
                        if dragged_now["sort_order"] != target_now["sort_order"] + 1:
                            problems.append(
                                "a vertical insert did not land directly below the target")

                # ---- the blank-space decision the gesture uses --------------------
                # ---- 手势使用的"空白处"判定 ---------------------------------------
                from PySide6.QtCore import QPointF

                if cards:
                    content = window.contentItem()
                    card = cards[0]
                    card_centre = card.mapToItem(content, card.property("width") / 2,
                                                 card.property("height") / 2)
                    blank_point = gap_point
                    over_card_allowed = page.blankMenuAllowed(card_centre.x(),
                                                              card_centre.y())
                    over_blank_allowed = page.blankMenuAllowed(blank_point.x(),
                                                               blank_point.y())
                    print("blankMenuAllowed(card) :", over_card_allowed)
                    print("blankMenuAllowed(blank):", over_blank_allowed)
                    if over_card_allowed:
                        problems.append(
                            "a right-click over a card was allowed to open the arrange menu")
                    if not over_blank_allowed:
                        problems.append(
                            "a right-click on blank space was refused the arrange menu")

                # ---- the WHOLE drop, performed the way the page performs it --------
                # ---- 完整放置流程，按页面的做法执行 -------------------------------
                #
                # The store is column-major and the grid is row-major, so a reorder is only
                # correct if the
                # persisted order transposes back to the visual one. This drives
                # `updateDropTarget` and
                # `finishDrag` - the same two calls a real drop makes - and then compares the
                # STORE's order
                # against the change the gesture asked for.
                # 存储是列主序、网格是行主序，因此只有"持久化后转置回来等于视觉顺序"时重排才是对的。这里驱动
                # `updateDropTarget` 与 `finishDrag`——真实放置所做的同样两次调用——再把"存储顺序"与手势要求的
                # 改动进行比较。
                if grid is not None and cards:
                    cols = page.property("gridColumns")
                    grid.setProperty("contentY", 0)
                    pump(0.2)

                    def model_order():
                        # The order the UI shows: the model's rows. NOT `get_emojis_by_group`,
                        # which is
                        # column-major - the model transposes it, and a reorder is defined in
                        # visual terms.
                        # UI 显示的顺序：模型的行。不是 `get_emojis_by_group`——那是列主序，而模型会转置它，
                        # 而重排是以视觉顺序定义的。
                        return [bridge.stickers.row(index)["id"]
                                for index in range(bridge.stickers.count)]

                    def drop(drag_index, target_index, fx):
                        current = model_order()
                        page.setProperty("dragStickerId", current[drag_index])
                        x, y = scene_point(margin + (target_index % cols) * cell_w
                                           + card_w * fx,
                                           margin + (target_index // cols) * cell_h
                                           + card_h / 2)
                        page.updateDropTarget(x, y)
                        mode = page.property("dropMode")
                        dropped = page.property("dropIndex")
                        target_id = current[dropped] if 0 <= dropped < len(current) else None
                        page.finishDrag()
                        pump(0.5)
                        state = model_order()
                        print(f"    drop(drag={current[drag_index]}, idx={dropped}, "
                              f"target={target_id}, mode={mode})")
                        print(f"      before {current[:8]}")
                        print(f"      after  {state[:8]}")
                        return current, mode, state

                    before, mode, after = drop(0, 1, 0.5)
                    print("flow swap     :", before, "->", after, "| mode =", mode)
                    if mode != "swap":
                        problems.append(f"a centre drop should swap, reported {mode}")
                    if after != [before[1], before[0]] + before[2:]:
                        problems.append(
                            f"swapping rows 0 and 1 gave {after}, expected them exchanged")

                    before, mode, after = drop(0, 2, 0.05)
                    print("flow insert   :", before, "->", after, "| mode =", mode)
                    if mode != "insert":
                        problems.append(f"a leading-edge drop should insert, reported {mode}")
                    # "Immediately before the target" means the two are ADJACENT in the new
                    # order - the
                    # dragged card's own index shifts as soon as it leaves its old slot, so
                    # comparing
                    # against a fixed index 2 was wrong (the card it was inserted before moved
                    # to 2).
                    # "紧邻目标之前"意味着在新顺序里两者相邻——被拖卡片一离开原槽位，自己的索引就变了，
                    # 因此与固定索引 2 比较是错的（它插入其前的那张卡片移到了 2）。
                    dragged_id, target_id = before[0], before[2]
                    adjacency_ok = (dragged_id in after and target_id in after
                                    and after.index(dragged_id) + 1 == after.index(target_id))
                    if not adjacency_ok:
                        problems.append(
                            f"the card should end immediately before its target, got {after}")

                    # ---- the drag ghost is an ITEM in the page, not a native window ----------
                    # ---- 拖拽幽灵是"页面里的元素"，不是原生窗口 -------------------------------
                    #
                    # Four reports in a row came from the top-level preview window: a white
                    # card, a preview
                    # stuck at a random position, a missing preview, and a light patch left
                    # over the library.
                    # All four are the compositor drawing a separate window. The ghost is bound to
                    # `dragStickerId`, so it is drawn by the same scene as the cards and cannot
                    # outlive the
                    # drag.
                    # 连续四次报告都来自那个顶层预览窗：白色卡片、预览卡在随机位置、预览消失、素材库上留下浅色
                    # 痕迹。四者都是"合成器绘制另一个窗口"。幽灵绑定到 `dragStickerId`，因此与卡片由同一场景
                    # 绘制，也不可能比拖拽活得更久。
                    ghost = window.findChild(QObject, "dragGhost")
                    if ghost is None:
                        problems.append("the drag ghost item is missing")
                    else:
                        page.setProperty("dragStickerId", -1)
                        pump(0.1)
                        if ghost.property("visible"):
                            problems.append("the drag ghost is visible with no drag in progress")

                        # The ghost must show the STICKER, not an empty panel: the URL comes
                        # from the
                        # bridge exactly as the card computes it.
                        # 幽灵必须显示"贴纸"而不是空面板：URL 由桥按卡片同样的方式生成。
                        preview_url = bridge.previewUrlFor(bridge.filePathOf(after[0]), 96)
                        if not preview_url:
                            problems.append("the ghost has no picture URL to show")
                        page.setProperty("dragPreviewUrl", preview_url)
                        page.setProperty("dragCardWidth", 96)
                        page.setProperty("dragCardHeight", 120)
                        page.setProperty("dragSceneX", 300)
                        page.setProperty("dragSceneY", 260)
                        page.setProperty("dragStickerId", after[0])
                        pump(0.2)
                        print("ghost         :", ghost.property("visible"),
                              "| size:", ghost.property("width"), ghost.property("height"),
                              "| at:", ghost.property("x"), ghost.property("y"))
                        if not ghost.property("visible"):
                            problems.append("the drag ghost did not appear during a drag")
                        if (ghost.property("width"), ghost.property("height")) != (96, 96):
                            problems.append(
                                "the drag ghost did not fit the sticker's aspect inside "
                                "the card slot")
                        # Centred on the scene point, in the page's own coordinates.
                        # 以场景坐标为中心，换算到页面自身坐标系。
                        scene = window.contentItem()
                        centre = scene.mapFromItem(window.findChild(QObject, "libraryPage"),
                                                  0, 0)
                        ghost_width = float(ghost.property("width"))
                        ghost_height = float(ghost.property("height"))
                        expected_x = 300 - centre.x() - ghost_width / 2
                        expected_y = 260 - centre.y() - ghost_height / 2
                        if (abs(ghost.property("x") - expected_x) > 2
                                or abs(ghost.property("y") - expected_y) > 2):
                            problems.append(
                                f"the drag ghost is not centred on the cursor "
                                f"({ghost.property('x')}, {ghost.property('y')} vs "
                                f"{expected_x}, {expected_y})")
                        # The picture inside the ghost must actually have loaded.
                        # 幽灵内的图片必须真的加载完成。
                        loaded = [child for child in ghost.findChildren(QObject)
                                  if "Image" in child.metaObject().className()]
                        if loaded:
                            painted = loaded[0].property("paintedWidth")
                            print("ghost painted :", painted, "(> 0 means the picture decoded)")
                            # `status` has no Python converter (`QQuickImageBase::Status`), so
                            # the decoded
                            # size is the measurable answer: a failed source paints nothing.
                            # `status` 没有 Python 转换器（`QQuickImageBase::Status`），因此"解码后的尺寸"才是
                            # 可度量的答案：加载失败的源不会绘制任何东西。
                            if not painted or painted <= 0:
                                problems.append(
                                    "the drag ghost's picture did not load")
                        else:
                            problems.append("the drag ghost has no image item")

                        page.setProperty("dragStickerId", -1)
                        pump(0.1)
                        if ghost.property("visible"):
                            problems.append("the drag ghost outlived the drag")
                # ---- a reorder must not scroll the view back to the top ----------
                # ---- 重排不得把视图滚回顶部 ---------------------------------------
                if grid is not None:
                    max_y = grid.property("contentHeight") - grid.property("height")
                    target_y = min(640.0, max(0.0, max_y - 40))
                    grid.setProperty("contentY", target_y)
                    pump(0.3)
                    before = grid.property("contentY")
                    print("scroll range  :", max_y, "| positioned at:", before)
                    all_rows = [row["id"] for row in backend.store.get_emojis_by_group(group)]
                    bridge.reorderSticker(all_rows[10], all_rows[100], 8)
                    pump(0.6)
                    after = grid.property("contentY")
                    print("contentY      :", before, "->", after)
                    if after < before - 1:
                        problems.append(
                            f"reordering scrolled the view back to the top ({before} -> {after})")
        finally:
            bridge.detach()
            del engine
    finally:
        backend.close()

    print()
    if problems:
        print("REORDER CHECK FAILED / 排序检查未通过")
        for problem in problems:
            print("  " + problem)
        return 1
    print("REORDER CHECK OK / 排序检查通过")
    print("  insert moves the card to a real position, swap exchanges, blank space is recognised")
    print("  插入确实把卡片移到真实位置、交换确实互换，且空白处能被识别")
    return 0


if __name__ == "__main__":
    import os as _os

    _status = main()
    sys.stdout.flush()
    sys.stderr.flush()
    _os._exit(_status)
