// The sticker library: card grid (image groups), masonry columns (text groups),
// the group tab bar, the full card menu, and multi-select edit mode.
//
// The grid is a `GridView` over the Python sticker model — Qt Quick virtualises
// it, so no lazy-loading code exists here. Text groups use the original
// project's masonry: the store owns (column, order), the model exposes one
// proxy per column, and each column is a plain `Column` inside one shared
// Flickable, so all columns scroll together exactly like the original grid.
//
// 贴纸库：卡片网格（图片分组）、瀑布流列（文字分组）、分组标签栏、完整卡片菜单，以及
// 多选编辑模式。
//
// 网格是 Python 贴纸模型之上的 `GridView`——Qt Quick 对其虚拟化，因此这里没有懒加载代码。
// 文字分组沿用原项目的瀑布流：存储层拥有（列, 位置），模型为每列暴露一个代理，每列是共享
// Flickable 里的一个普通 `Column`，因此所有列像原版网格一样一起滚动。

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"
import "../components/ui"

Item {
    id: page
    // Named so a check can drive the sweep state machine directly.
    //
    // The long-press semantics live entirely in `beginSweep`/`applySweep`/`endSweep` plus a
    // timer, and
    // verifying them through real mouse events would mean crossing the overlay's hit test - a
    // different
    // mechanism from the one under test. An explicit name lets the state machine be exercised
    // on its
    // own: hold -> armed, release before the hold -> toggle.
    // 命名使检查能直接驱动扫选状态机。
    //
    // 长按语义完全住在 `beginSweep`/`applySweep`/`endSweep` 加一个定时器里，而用真实鼠标事件验证它们
    // 还要穿过覆盖层的命中测试——那是与被测机制不同的另一套东西。显式名称让状态机可以被单独驱动：
    // 按住 → 武装，未达按住即释放 → 切换。
    objectName: "libraryPage"
    required property var app

    // ---- metrics ----------------------------------------------------------
    //
    // Read from the theme so they cannot drift from the original project's
    // `emoji_item` / `FlowLayout` values (the first QML version had drifted to a
    // 76px card against the original's 100).
    // 从主题读取，使它们不会与原项目的 `emoji_item` / `FlowLayout` 取值漂移（第一个
    // QML 版本曾漂移到 76px 卡片，而原项目是 100）。
    readonly property int cardSize: theme.cardSizeBase
    readonly property int nameStrip: theme.nameStrip
    readonly property int cardGap: theme.cardGap
    readonly property int gridMargin: theme.gridMargin

    // The height a card devotes to its name strip, or 0 when names are hidden.
    //
    // ONE value used by the cell, the delegate and (through `StickerCard`) the card
    // itself. It used to be `nameStrip` here and `nameFontSize + 10` there, so raising
    // the name font above 12 made every card taller than its cell - the rows
    // overlapped - and hiding names left a 22 px hole under every card.
    // 卡片为名称条留出的高度；隐藏名称时为 0。
    //
    // 单元格、委托以及（经 `StickerCard`）卡片自身"共用"这一个值。它过去在这里是
    // `nameStrip`、在那里是 `nameFontSize + 10`，于是把名称字号调到 12 以上会让每张卡片
    // 高过自己的单元格——行与行重叠——而隐藏名称会在每张卡片下方留下 22 像素的洞。
    readonly property int nameHeight: (page.app && page.app.showNames)
                                      ? Math.max(page.nameStrip,
                                                 page.app.nameFontSize + 10)
                                      : 0

    // How many columns the image grid currently shows. Used by "one-click tidy":
    // the store needs a column count, and the page is the only place that knows the
    // cell width and margins. Duplicating the formula in Python would let the two
    // drift, and a tidy that packs one column too many clips the last one.
    //
    // Named `gridColumnCount` rather than `gridColumns`: a function and a property
    // cannot share a name in QML - the property shadowed the function, so the only
    // caller (`rearrangeGroup(gridColumns())`) threw `TypeError: ... is not a
    // function` and "tidy" silently did nothing.
    // 图片网格当前显示多少列。供"一键整理"使用：存储层需要列数，而页面是唯一知道单元格
    // 宽度与边距的地方。在 Python 里再复制一套公式会让两者漂移，而多排一列的整理会裁掉
    // 最后一列。
    //
    // 命名为 `gridColumnCount` 而不是 `gridColumns`：QML 里函数与属性不能同名——属性会遮蔽
    // 函数，于是唯一的调用点（`rearrangeGroup(gridColumns())`）抛出
    // `TypeError: ... is not a function`，"一键整理"静默失效。
    function gridColumnCount() {
        var cell = grid.cellWidth
        if (!(cell > 0))
            return 1
        var usable = grid.width - 2 * page.gridMargin
        return Math.max(1, Math.floor(usable / cell))
    }

    // ---- mode -------------------------------------------------------------
    //
    // Multi-select edit mode. Entry points: the card context menu and the edit
    // bar; exit: the bar's exit button, a group switch, or a library reload.
    // 多选编辑模式。入口：卡片右键菜单与编辑操作栏；出口：操作栏的退出按钮、切换分组
    // 或素材库重载。
    property bool editMode: false
    function exitEditMode() {
        page.editMode = false
        page.sweepActive = false
        if (page.app)
            page.app.stickers.clearSelection()
    }

    // ---- drag-to-select state -------------------------------------------
    //
    // The DIRECTION of a sweep, latched when a card is pressed, plus whether a sweep is running.
    // Both live on the page because the gesture spans cards: the card that took the press is not
    // the card the pointer ends up over (measured in `tests/probe_drag_delivery.py` - the press
    // owner receives 0 releases when the pointer leaves it), so no single card can own the
    // gesture.
    //
    // `sweepLatch` is what each card applies to itself as the pointer enters it, so a drag from
    // an UNSELECTED card selects what it crosses and a drag from a SELECTED card deselects it.
    //
    // 拖拽选择的状态。
    //
    // 扫选的"方向"，在卡片被按下时锁定；以及扫选是否正在进行。两者都在页面上，因为该手势跨越卡片：
    // 接收按下的卡片并不是指针最终所在的卡片（`tests/probe_drag_delivery.py` 实测——指针离开后
    // 按下者收到 0 次释放），因此没有哪一张卡片能拥有该手势。
    //
    // `sweepLatch` 是每张卡片在指针进入自身时应用的值，因此从"未选中"卡片开始的拖拽会选中它掠过的，
    // 而从"已选中"卡片开始的拖拽会取消选中。
    property bool sweepActive: false
    property bool sweepLatch: true
    // The card that started the sweep, so a plain click on it still toggles exactly once instead
    // of toggling on press and again on release.
    // 发起扫选的那张卡片，使对它的普通单击仍只切换一次，而不是按下时切换、释放时又切换一次。
    property int sweepOriginId: -1
    // Whether the pointer ever moved to a DIFFERENT card. A press-and-release on one card with no
    // movement is a plain click, and must toggle; anything else is a sweep, which has already
    // applied the latch to every card it crossed including the origin.
    // 指针是否曾移动到"另一张"卡片。在单张卡片上按下并释放且没有移动，就是普通单击、必须切换；
    // 其他情况都是扫选，而扫选已经把锁定值应用到包括起点在内的每一张掠过的卡片。
    property bool sweepMoved: false


    // Last grid index the sweep painted, so a fast drag can fill the gap.
    // 扫选上次涂抹的网格索引，使快速拖动能填补空洞。
    property int sweepLastIndex: -1

    // Which stickers are ACTUALLY on screen, as an id list the cards test themselves against.
    //
    // Computed from `contentY`, the cell height and the column count - the same arithmetic the
    // sweep's
    // hit test uses - because the view does not expose delegate geometry usefully (every delegate
    // reported `y == 0` in measurement) and does not hide off-screen delegates either (60 of
    // 60 stayed
    // `visible` and stayed registered, which is what starved the animator's cap and froze the
    // top half).
    //
    // One extra row above and below is included so a card is already registered by the time it
    // scrolls
    // in, instead of appearing frozen for a frame.
    //
    // The range is turned into ids by ONE Python call (`stickerIdsInRange`). Building the list cell
    // by cell with `model.index()` + `model.data()` cost 2-3 Python round trips PER CELL, and the
    // whole binding was re-evaluated on every selection change because its dependencies included
    // `stickers.count` while selection used to notify through `countChanged` (measured: 20
    // selection
    // toggles caused 420 `model.data` calls). Selection now has its own notify signal, and the ids
    // are fetched with a single call.
    // 真正在屏幕上的贴纸，作为 id 列表供卡片自测。
    //
    // 由 `contentY`、单元格高度与列数算出——与扫选命中测试同一套算术——因为视图既没有暴露可用的委托
    // 几何（实测每个委托项的 `y` 都为 0），也不会隐藏离屏委托（60 个全部保持 `visible`、全部保持注册，
    // 这才是饿死动画器上限、冻住上半屏的原因）。
    //
    // 上下各多含一行，使卡片在滚入之前就已注册，而不是入屏后先冻一帧。
    //
    // 区间经"一次" Python 调用（`stickerIdsInRange`）换成 id。逐格用 `model.index()` 加
    // `model.data()` 构造列表会"每格"付出 2-3 次 Python 往返，而整个绑定在每次选择变化时都会被重算，
    // 因为其依赖里含 `stickers.count` 而选择过去经 `countChanged` 通知（实测 20 次选择切换导致 420 次
    // `model.data` 调用）。现在选择有自己的 notify 信号，id 也由一次调用取得。
    readonly property var activeAnimIds: {
        if (!page.app || page.isTextGroup)
            return []
        var total = page.app.stickers.count
        if (!total)
            return []
        var cols = page.gridColumns
        var first = Math.max(0, (page.gridFirstVisibleRow - 1) * cols)
        var last = Math.min(total - 1, (page.gridLastVisibleRow + 2) * cols - 1)
        if (last < first)
            return []
        return page.app.stickerIdsInRange(first, last)
    }

    // Qt's GridView derives its column count as
    // `floor((width - leftMargin - rightMargin) / cellWidth)` - WITHOUT the cell
    // spacing. This used to add `cardGap`, so whenever the remainder landed in the
    // last `cardGap` pixels of a cell the page believed there was one more column
    // than the view actually had: the in-viewport range shifted by a row (edge
    // GIFs never registered, so they stayed still) and the drag hit test named the
    // wrong destination card (wrong column). Measured with cellWidth 108, margins
    // 8, width 548: the view had 4 columns, this formula said 5.
    // Qt 的 `GridView` 列数是
    // `floor((width - leftMargin - rightMargin) / cellWidth)`——"不含"单元格间距。
    // 这里过去多加了 `cardGap`，于是当余数落在单元格最后 `cardGap` 像素内时，页面认为的列数比视图
    // 实际多一列：在屏区间整体偏移一行（边缘 GIF 永不注册、因而静止不动），拖拽命中测试也会指错
    // 目标卡片（错列）。实测 cellWidth 108、边距 8、宽 548：视图是 4 列，此公式给出 5。
    readonly property int gridColumns: Math.max(1, Math.floor(
        (grid.width - grid.leftMargin - grid.rightMargin) / grid.cellWidth))
    readonly property int gridFirstVisibleRow: Math.max(0, Math.floor(
        (grid.contentY - grid.topMargin) / grid.cellHeight))
    readonly property int gridLastVisibleRow: Math.floor(
        (grid.contentY + grid.height - grid.topMargin) / grid.cellHeight)

    function beginSweep(stickerId) {
        if (!page.app || !page.editMode)
            return
        page.sweepOriginId = stickerId
        page.sweepLatch = !page.app.stickers.isSelected(stickerId)
        page.sweepActive = true
        page.sweepMoved = false
        page.sweepLastIndex = -1
        // Applied IMMEDIATELY, with no hold delay.
        //
        // A previous version waited 280 ms before arming the sweep, copying the original project's
        // long-press timer. That timer exists there because the original also supports
        // click-and-drag
        // to REORDER in the same grid, so a press had to be disambiguated before it could mean
        // "select". Here the two never compete: edit mode disables reordering, and a press in edit
        // mode can only mean "select". Making the user wait for a gesture that has no alternative
        // reading is pure latency - the press-and-drag IS the selection.
        //
        // Applying here is also what keeps a plain click correct: the latch is the OPPOSITE of the
        // anchor's current state, which is precisely what a toggle does, so `endSweep` needs no
        // separate toggle step.
        // 立即应用，没有按住延迟。
        //
        // 上一版在武装扫选前等待 280 毫秒，照搬了原项目的长按定时器。那个定时器在原项目里存在，是因为原
        // 项目同一网格里还支持"点击拖动排序"，因此按下必须先被消歧才能表示"选择"。这里两者从不竞争：编辑
        // 模式会禁用重排，编辑模式下的按下只可能表示"选择"。让用户为一种没有第二种解释的手势等待，纯粹是
        // 延迟——按下拖动"就是"选择。
        //
        // 在此应用也正是让普通单击保持正确的原因：锁定值是锚点当前状态的反面，那恰好就是切换所做的事，
        // 因此 `endSweep` 不需要额外的切换步骤。
        page.app.stickers.setSelected(stickerId, page.sweepLatch)
    }

    function applySweep(stickerId) {
        if (!page.sweepActive || !page.app)
            return
        if (stickerId !== page.sweepOriginId)
            page.sweepMoved = true
        page.app.stickers.setSelected(stickerId, page.sweepLatch)
    }

    // Apply the sweep from a SCENE position, used by the pressed card's own move events.
    //
    // Converting to grid coordinates here instead of in the card keeps the hit test in one
    // place: the
    // card knows where the pointer is, the page knows which cell that is.
    // 从"场景"坐标应用扫选，供被按下卡片的移动事件调用。
    //
    // 在这里而不是在卡片里换算成网格坐标，使命中测试只在一处：卡片知道指针在哪，页面知道那是哪一格。
    function sweepAt(sceneX, sceneY) {
        if (!page.sweepActive || !page.app || page.isTextGroup)
            return
        var local = grid.mapFromItem(null, sceneX, sceneY)
        // CONTENT coordinates, not viewport coordinates.
        //
        // `GridView.indexAt` expects content coordinates, and passing viewport ones is off by
        // `contentY`: with the grid scrolled 300 px the same point resolved to index 0 where the
        // geometry says 15 - the reported "I drag downwards and the cards ABOVE get selected". It
        // looked correct near the top of the list only because `contentY` is then ~0.
        // 用"内容"坐标，而不是视口坐标。
        //
        // `GridView.indexAt` 期望内容坐标，传视口坐标会差一个 `contentY`：网格滚动 300px 时同一个点被
        // 解析成 index 0，而几何上应为 15——正是用户报告的"我往下拖，选中的却是上面的卡片"。在列表顶部
        // 附近看起来正常，只是因为那时 `contentY` 约为 0。
        var index = grid.indexAt(local.x + grid.contentX, local.y + grid.contentY)
        if (index < 0)
            return
        page.applySweepRange(index)
    }

    // Apply the latch to every index between the previous one and this one.
    //
    // A fast drag reports positions far apart - a move can jump several cells - so painting
    // only the
    // sampled index leaves gaps, which is the "high-frequency drag skips cards" half of the report.
    // Filling the span is what the original's `apply_drag_selection` does with its remembered last
    // position.
    // 把锁定值应用到"上一个"索引与当前索引之间的每一个。
    //
    // 快速拖动上报的位置相距很远——一次移动可能跨过好几格——因此只涂抹采样的那个索引会留下空洞，这正是
    // 用户报告里"高频拖动漏选"的那一半。填满这段区间，正是原版 `apply_drag_selection` 用它记住的上一个
    // 位置所做的事。
    function applySweepRange(index) {
        if (!page.app || !grid.model)
            return
        var last = page.sweepLastIndex
        // Fill the gap ONLY within one column.
        //
        // A contiguous index range looks tempting - a fast drag jumps several cells and
        // painting just
        // the sampled one leaves holes - but indices wrap across ROWS: filling 15..25 paints three
        // whole rows, so dragging down one column would select every card beside it. That is
        // its own
        // version of "cards I never touched got selected".
        //
        // Same column means the indices differ by a whole number of rows, so the span between
        // them is
        // exactly the cells the pointer passed through.
        // 只在"同一列"内填补空隙。
        //
        // 连续索引区间看起来很诱人——快速拖动会跳过好几个格子，只涂抹采样的那个会留下空洞——但索引是
        // 跨"行"回绕的：填 15..25 会涂抹整整三行，于是沿一列向下拖动会选中它旁边的每一张卡片。那本身
        // 就是另一种"我没碰过的卡片被选中"。
        //
        // 同一列意味着两个索引相差整数行，因此它们之间的跨度恰好是指针经过的那些格子。
        var cols = Math.max(1, Math.floor((grid.width - grid.leftMargin - grid.rightMargin)
                                          / grid.cellWidth))
        var sameColumn = last >= 0 && (last % cols) === (index % cols)
        var lo = sameColumn ? Math.min(last, index) : index
        var hi = sameColumn ? Math.max(last, index) : index
        // Step by a ROW (one column count), not by one.
        //
        // Adding one walks into the neighbouring columns - the same over-selection the block
        // comment
        // above warns about, reintroduced by the loop increment. One row is `cols` indices, which
        // stays in the column the pointer is in.
        // 按"一行"（一个列数）步进，而不是按一。
        //
        // 加一会在相邻列之间游走——正是上面块注释警告的那种过度选中，只是由循环增量重新引入。一行等于
        // `cols` 个索引，那才停留在指针所在的那一列。
        var step = sameColumn ? cols : 1
        for (var i = lo; i <= hi; i += step) {
            var id = grid.model.data(grid.model.index(i, 0), page.app.stickerIdRole)
            if (id === undefined || id === null)
                continue
            page.app.stickers.setSelected(id, page.sweepLatch)
        }
        page.sweepLastIndex = index
    }

    function endSweep() {
        // Nothing to undo and nothing to toggle: the press already applied the latch, which for a
        // single card is exactly a toggle. Only the flags are cleared.
        // 无需撤销也无需切换：按下时已经应用了锁定值，而对单张卡片而言那恰好就是切换。只清除标志。
        page.sweepActive = false
        page.sweepOriginId = -1
        page.sweepMoved = false
        page.sweepLastIndex = -1
    }

    // Open the move picker for the edit-mode SELECTION.
    //
    // The toolbar button calls this so the shell does not need to know the dialog's id: the
    // page owns the dialogs, and reaching into another file's object tree by id is exactly how
    // the previous menu-based version became hard to reason about.
    // 为编辑模式的"选择"打开移动选取器。
    //
    // 工具栏按钮调用它，使外壳无需知道对话框的 id：对话框由页面拥有，而靠 id 去伸进另一个文件的
    // 对象树，正是此前基于菜单的版本变得难以推理的原因。
    function openMoveForSelection() {
        moveDialog.openForSelection()
    }

    // Drag-reorder state: which sticker is in flight, and which MODEL ROW the
    // insert indicator sits at (and on which side of it). The page owns the hit
    // test because QML DropArea delivery proved unreliable for a delegate drag
    // whose payload item follows the cursor — the drop events never arrived, on
    // or off screen. `childAt`/cell arithmetic over the same geometry is
    // deterministic and testable.
    // 拖拽排序状态：哪个贴纸正在拖动，插入指示条位于哪个模型行（以及哪一侧）。命中测试
    // 由页面负责：QML DropArea 对"载荷对象跟随光标"的委托拖拽投递不可靠——屏上屏下
    // 放置事件都不到达。基于同一几何的 childAt/单元格算术是确定且可测的。
    property int dragStickerId: -1
    property int dropIndex: -1
    property bool dropAfter: false
    // `insert` moves the cards between the drop point; `swap` exchanges the two cards. The
    // cursor decides:
    // near an edge of a card the gesture reads as "put it here", over the middle as "exchange
    // these two".
    // `insert` 会把卡片挪到落点之间；`swap` 交换两张卡片。由光标决定：靠近某张卡片边缘读作"放在这里"，
    // 落在正中读作"这两张互换"。
    property string dropMode: "insert"
    // How much of a card counts as its middle. 0.30..0.70 is deliberately generous: an insert
    // is easier to
    // undo by trying again than a swap is to notice, and the edges still give a usable strip.
    // 卡片多大范围算"正中"。0.30..0.70 刻意给得宽松：插错了重试一次即可，而"该交换却插入了"不容易被察觉，
    // 边缘仍留有可用的条带。
    readonly property real swapBandMin: 0.30
    readonly property real swapBandMax: 0.70
    // The INSERT band: the outer 30% of a cell on each axis, which includes the gap between
    // cells. A cursor
    // in that band is an insert; the remaining middle 40% is a swap. Stated as a collision
    // zone rather than
    // as "near the edge" because the latter was never measurable and the insert indicator felt
    // random.
    // 插入带：单元格每个轴上外侧的 30%，其中包含卡片之间的间隙。光标落在该带即为插入；剩下的中间 40% 为
    // 交换。把它写成"碰撞区"而不是"靠近边缘"，因为后者从来不可度量，插入指示条因此显得随机。
    readonly property real insertBand: 0.30
    // True when the pending insert is on the card's TOP or BOTTOM edge, which draws a
    // horizontal bar
    // instead of the vertical one.
    // 当待定的插入位于卡片"上/下"边缘时为真，此时画横条而不是竖条。
    property bool dropVertical: false
    // A page-level INSERT GUIDE: one bar at the boundary the drop would use,
    // drawn OUTSIDE the delegate so it cannot be clipped by a cell, hidden behind
    // a neighbour, or left behind by a recycled delegate. The old per-card bars
    // were reported as unstable, and they genuinely are: they live inside a
    // delegate whose x/y/z changes while the view scrolls.
    //
    // The same overlay serves the grid and the masonry. For the grid the cell is
    // arithmetic; for the masonry the target CARD is looked up by model row and
    // mapped into page coordinates, because its column and height are data-driven.
    // 页面级"插入引导条"：在放置将使用的边界画一条，位于委托"之外"，因此不会被单元格裁剪、
    // 不会被邻居盖住，也不会被回收的委托遗留下来。旧的卡片内指示条被报告为不稳定，而且确实
    // 如此：它们位于滚动时 x/y/z 会变化的委托内部。
    //
    // 同一个覆盖层同时服务网格与瀑布流。网格用单元格算术；瀑布流按模型行找到目标"卡片"并映射
    // 到页面坐标，因为它的列与高度由数据决定。
    readonly property bool insertGuideVisible: {
        if (page.dragStickerId < 0 || page.dropMode !== "insert"
                || page.dropIndex < 0 || !page.app)
            return false
        if (page.dropIndex >= page.app.stickers.count)
            return false
        if (page.isTextGroup && !page.guideCard)
            return false
        var target = page.app.stickers.row(page.dropIndex)
        return !!target && target.id !== undefined
                && target.id !== page.dragStickerId
    }
    function masonryCardForRow(row) {
        if (!page.isTextGroup || row < 0)
            return null
        for (var c = 0; c < masonryRow.children.length; c++) {
            var column = masonryRow.children[c]
            if (!column || !column.children)
                continue
            for (var i = 0; i < column.children.length; i++) {
                var child = column.children[i]
                if (child && child.modelRow === row)
                    return child
            }
        }
        return null
    }
    readonly property var guideCard: page.masonryCardForRow(page.dropIndex)
    readonly property point guideCardOrigin: page.guideCard
        ? page.guideCard.mapToItem(page, 0, 0) : Qt.point(0, 0)
    // The grid lives inside a ScrollView, so `grid.x/y` are in the ScrollView's
    // content space, not the page's. Mapping the origin once keeps the overlay
    // aligned after any layout change.
    // 网格位于 ScrollView 内，因此 `grid.x/y` 属于 ScrollView 内容空间而非页面空间。把原点
    // 映射一次，是覆盖层在任何布局变化后仍对齐的原因。
    readonly property point gridOrigin: grid.mapToItem(page, 0, 0)
    readonly property int guideColumn: Math.max(
        0, page.dropIndex % Math.max(1, page.gridColumns))
    readonly property int guideRow: Math.floor(
        Math.max(0, page.dropIndex) / Math.max(1, page.gridColumns))
    readonly property real guideLeft: page.isTextGroup
        ? page.guideCardOrigin.x
        : page.gridOrigin.x + page.guideColumn * grid.cellWidth - grid.contentX
    readonly property real guideTop: page.isTextGroup
        ? page.guideCardOrigin.y
        : page.gridOrigin.y + page.guideRow * grid.cellHeight - grid.contentY
    readonly property real guideWidth: page.isTextGroup
        ? (page.guideCard ? page.guideCard.width : 0) : grid.cellWidth
    readonly property real guideHeight: page.isTextGroup
        ? (page.guideCard ? page.guideCard.height : 0) : grid.cellHeight
    // The dragged card's size, so the in-scene ghost can be scaled like the card it left.
    // 被拖卡片的尺寸，使场景内的"幽灵"能像它离开的那张卡片一样缩放。
    property real dragCardWidth: 96
    property real dragCardHeight: 96
    // The picture to draw in the ghost, taken from the card that started the drag.
    // 幽灵要绘制的图片，取自开始拖拽的那张卡片。
    property string dragPreviewUrl: ""
    // The payload the floating card needs beyond a still preview: the original
    // file URL (so an animated GIF keeps playing), and the text for a text card.
    // 悬浮卡片除静态预览外还需要的东西：原始文件 URL（使动画 GIF 继续播放），以及
    // 文字卡片的内容。
    property string dragMediaUrl: ""
    property bool dragIsText: false
    property string dragText: ""
    property bool dragAnimated: false
    // The sticker's own width/height ratio, so the ghost is not a square card with
    // white bands above and below a wide GIF.
    // 贴纸自身的宽高比，使悬浮卡片不会变成上下带白边的方形卡。
    property real dragAspect: 1.0
    // Where the ghost draws, in this page's coordinates, taken from the last scene position the drag
    // reported (the heartbeat keeps this alive while the pointer is still).
    // "幽灵"在本页面坐标系中的位置，取自拖拽最后报告的场景坐标（心跳在指针静止时保持它存活）。
    readonly property point dragScenePoint: {
        var scene = page.Window.window ? page.Window.window.contentItem : null
        if (!scene)
            return Qt.point(0, 0)
        return page.mapFromItem(scene, page.dragSceneX, page.dragSceneY)
    }

    // The last position a drag reported, kept so the heartbeat below has something to send
    // while the
    // pointer is stationary.
    // 拖拽最后报告的位置，供下面的心跳在指针静止时继续发送。
    property real dragSceneX: 0
    property real dragSceneY: 0
    // Guards the hand-off to a native file drag so a queued move event cannot
    // start a second QDrag while the first one is still inside its nested loop.
    // 保护向原生文件拖拽的交接，防止排队中的移动事件在第一次 QDrag 仍处于嵌套循环时
    // 启动第二次拖拽。
    property bool externalDragInProgress: false
    // Last sticker handed to a native file drag, -1 when none. Kept as a real
    // property (not just a local) so the hand-off is testable and a status line
    // can report it later.
    // 最近交给原生文件拖拽的贴纸，未发生为 -1。保留为真实属性（而非局部变量），使交接
    // 可测试，也便于以后在状态栏提示。
    property int externalDragRequestedId: -1

    // Safety net for a gesture that loses its grab without a release/cancel
    // event. Without it the floating card could stay on screen and the page would
    // keep `dragStickerId` forever. 45s is longer than any intentional hold.
    // 手势丢失抓取且没有 release/cancel 事件时的安全网。没有它，悬浮卡可能永久留在屏幕上，
    // 页面会一直保留 `dragStickerId`。45 秒长于任何有意的长按。
    Timer {
        id: dragWatchdog
        interval: 45000
        repeat: false
        running: page.dragStickerId >= 0 && !page.externalDragInProgress
        onTriggered: {
            if (page.app)
                page.app.logDrag("watchdog timeout id=" + page.dragStickerId)
            page.abortDrag()
        }
    }

    function maybeStartExternalDrag(sceneX, sceneY) {
        // A reorder drag that leaves the window becomes a NATIVE file drag: that
        // is the only mechanism that can carry a file into another application.
        // A QML floating window can follow the cursor, but dropping it onto a chat
        // window transfers nothing - the chat never sees a drag-and-drop payload.
        // The OS drag image replaces the in-scene ghost at the boundary, and the
        // guard keeps the hand-off to exactly one QDrag.
        // 离开窗口的重排拖拽会变成"原生文件拖拽"：这是能把文件送进其他应用的唯一机制。
        // QML 悬浮窗能跟随光标，但把它放到聊天窗口上不会传递任何数据——聊天窗口根本收不到
        // 拖放载荷。到边界时由系统拖拽图像接替场景内的幽灵，guard 保证只启动一次 QDrag。
        if (page.dragStickerId < 0 || page.externalDragInProgress)
            return false
        var scene = page.Window.window ? page.Window.window.contentItem : null
        if (!scene)
            return false
        // 16 px of tolerance: leaving by a pixel is almost always an accidental
        // overshoot while reordering near the edge, not a deliberate drag-out.
        // 16px 容差：只越界一像素几乎总是贴边重排时的误触，而不是有意的拖出。
        var margin = 16
        if (sceneX >= -margin && sceneY >= -margin
                && sceneX <= scene.width + margin
                && sceneY <= scene.height + margin)
            return false
        var stickerId = page.dragStickerId
        page.externalDragInProgress = true
        page.externalDragRequestedId = stickerId
        // Keep `dragStickerId` alive while the native drag runs. The ghost is
        // hidden by `externalDragInProgress`, and if `startFileDrag` reports that
        // it could not start (no row, no path, destroyed window) the in-scene drag
        // is still usable. Clearing it first was the "card detaches from the mouse
        // and cannot leave the window" failure: one failed hand-off killed the
        // gesture with no release and no log.
        // 原生拖拽运行期间保留 `dragStickerId`。幽灵由 `externalDragInProgress` 隐藏；
        // 若 `startFileDrag` 报告无法启动（没有行、没有路径、窗口已销毁），场景内拖拽仍
        // 可用。先清掉它正是"卡片脱离鼠标且无法拖出窗口"的失败：一次交接失败就杀死了
        // 手势，既没有 release 也没有日志。
        var started = page.app ? page.app.startFileDrag(
            stickerId, page.Window.window) : false
        page.externalDragInProgress = false
        if (started) {
            page.dragStickerId = -1
            page.dropIndex = -1
            page.dropMode = "insert"
        } else {
            page.externalDragRequestedId = -1
        }
        return started
    }

    function updateDropTarget(sceneX, sceneY) {
        if (page.dragStickerId < 0)
            return
        page.dragSceneX = sceneX
        page.dragSceneY = sceneY
        // The All view is an aggregation: there is no concrete group to write an
        // order into, so it shows the floating card but never a drop target.
        // "全部"是聚合视图：没有可写入顺序的具体分组，因此只显示悬浮卡片，绝不显示
        // 放置目标。
        if (page.allView) {
            page.dropIndex = -1
            page.dropMode = "insert"
            return
        }
        if (page.isTextGroup)
            page._hitTestMasonry(sceneX, sceneY)
        else
            page._hitTestGrid(sceneX, sceneY)
    }

    function updateDragMove(sceneX, sceneY) {
        // A move is the only event that may hand the gesture to the OS: by the
        // time `dragEnded` runs, the button is already up and `QDrag` would have
        // nothing to grab.
        // 只有移动事件可以把手势交给系统：等到 `dragEnded` 时按钮已经抬起，
        // `QDrag` 没有可抓取的东西。
        if (page.dragStickerId < 0)
            return
        if (page.maybeStartExternalDrag(sceneX, sceneY))
            return
        page.updateDropTarget(sceneX, sceneY)
    }

    function abortDrag() {
        // A drag whose card was destroyed (model reload, group/filter switch) never
        // receives `dragEnded`; without this the floating preview and the drop marker
        // stayed frozen on screen forever, and no later click cleared them.
        // 卡片被销毁（模型重载、切换分组/筛选）的拖拽永远收不到 `dragEnded`；没有这里，
        // 浮动预览与放置指示会永久冻结在屏幕上，之后任何点击都清不掉它们。
        if (page.dragStickerId >= 0 && page.app)
            page.app.logDrag("aborted id=" + page.dragStickerId
                             + " drop=" + page.dropIndex)
        page.dragStickerId = -1
        page.dropIndex = -1
        page.dropMode = "insert"
        page.dropAfter = false
        page.externalDragInProgress = false
        page.externalDragRequestedId = -1
    }

    function finishDrag() {
        if (page.dragStickerId >= 0 && page.app)
            page.app.logDrag("released id=" + page.dragStickerId
                             + " all=" + page.allView)
        // All view: the floating card was only a preview; releasing must not write
        // any order, because there is no group whose order it could be.
        // “全部”视图：悬浮卡片只是预览；松手不得写入任何顺序，因为没有可写入顺序的分组。
        if (page.allView) {
            // A normal release in All is not an abort: clear the preview without
            // writing an order, and without declaring an error in the log.
            // 全部视图中的正常松手不是中止：清掉预览、不写顺序，也不在日志里声明错误。
            page.dragStickerId = -1
            page.dropIndex = -1
            page.dropMode = "insert"
            page.dropAfter = false
            return
        }
        if (page.dragStickerId >= 0 && page.dropIndex >= 0
                && page.app && page.dropIndex < page.app.stickers.count) {
            var row = page.app.stickers.row(page.dropIndex)
            if (row && row.id !== undefined && row.id !== page.dragStickerId) {
                // The COLUMN COUNT goes with the request: the store is column-major while the
                // grid is
                // row-major, so a reorder is only well-defined once the store knows how the
                // visual order is
                // folded into columns. See `Bridge._reorder_sticker`.
                //
                // In a TEXT group that count is the MASONRY's, not the image grid's. Using
                // `gridColumns` here rewrote a 3-column masonry as 6 columns (the hidden
                // GridView still reports the image-grid geometry): the layout was persisted
                // broken, cards overflowed and could not be scrolled to horizontally.
                // 请求里带上"列数"：存储是列主序而网格是行主序，因此只有在存储层知道视觉顺序如何折进列之后，
                // 重排才是良定义的。见 `Bridge._reorder_sticker`。
                //
                // 文字分组里那个列数是"瀑布流"的列数，不是图片网格的列数。在此用 `gridColumns` 会把
                // 3 列的瀑布流重写成 6 列（隐藏的 GridView 仍然报告图片网格的几何）：排版被持久损坏，
                // 卡片溢出且无法横向滚动到。
                var columns = page.isTextGroup ? page.app.textColumnCount
                                               : page.gridColumns
                if (page.dropMode === "swap")
                    page.app.swapSticker(page.dragStickerId, row.id, columns)
                else if (page.dropVertical)
                    // A top/bottom edge is a COLUMN-direction insert: use the
                    // target's (column, order), not the next slot in row-major
                    // order. Text masonry uses the same column semantics.
                    // 上/下边缘是"列方向"插入：使用目标的（列, 位置），而不是行主序的
                    // 下一格。文字瀑布流也使用相同的列语义。
                    page.app.reorderStickerVertical(page.dragStickerId,
                                                     row.id, page.dropAfter)
                else if (page.dropAfter)
                    page.app.reorderStickerAfter(page.dragStickerId, row.id, columns)
                else
                    page.app.reorderSticker(page.dragStickerId, row.id, columns)
            }
        }
        page.dragStickerId = -1
        page.dropIndex = -1
        page.dropMode = "insert"
    }

    function blankMenuAllowed(sceneX, sceneY) {
        // Should a right-click at this scene point open the arrange menu?
        //
        // A named function rather than inline logic inside the MouseArea, so a check can ask
        // the SAME
        // question the gesture asks (synthetic mouse events do not travel through QML's
        // delivery in the
        // offscreen test environment, so the decision - not the delivery - is what is testable).
        // 该场景坐标处的右键是否应打开整理菜单？
        //
        // 用命名函数而不是把逻辑写在 MouseArea 里，使检查能问"手势问的同一个问题"（在离屏测试环境中合成鼠标
        // 事件不会经过 QML 的投递，因此可测的是"判定"，而不是"投递"）。
        return page.app !== null && page.app !== undefined
                && !page.cardAt(sceneX, sceneY)
    }

    function cardAt(sceneX, sceneY) {
        // True when a CARD is under a window-content point.
        //
        // The arrange menu is raised only where there is no card, so this cannot be a rough
        // rectangle: it
        // has to use the same geometry as the drop hit test, including the gap strip at the
        // end of each
        // cell (which belongs to the blank space, not to the card).
        // 窗口内容坐标下"有卡片"时为真。
        //
        // 整理菜单只在"没有卡片"的地方弹出，因此这里不能是粗略矩形：必须使用与放置命中测试相同的几何，
        // 包括每个单元格尾部属于空白、而不属于卡片的那条间隙。
        var scene = page.Window.window ? page.Window.window.contentItem : null
        if (!scene || !page.app || !page.app.stickers)
            return false
        if (page.isTextGroup) {
            var m = masonryRow.mapFromItem(scene, sceneX, sceneY)
            var column = masonryRow.childAt(m.x, m.y)
            if (!column)
                return false
            var local = column.mapFromItem(masonryRow, m.x, m.y)
            return column.childAt(local.x, local.y) !== null
        }
        var p = grid.mapFromItem(scene, sceneX, sceneY)
        // Same margin rule as `_hitTestGrid`: `contentX` already contains the margin.
        // 与 `_hitTestGrid` 相同的 margin 规则：`contentX` 已包含 margin。
        var cx = p.x + grid.contentX
        var cy = p.y + grid.contentY
        if (cx < 0 || cy < 0)
            return false
        var col = Math.floor(cx / grid.cellWidth)
        var row = Math.floor(cy / grid.cellHeight)
        var withinX = cx - col * grid.cellWidth
        var withinY = cy - row * grid.cellHeight
        // The clickable card is the BODY, not the whole cell: the cell also
        // contains the inter-card gap and the name strip below the picture. The
        // old test included both, so once the grid was full the only blank strip
        // was the last `cardGap` pixels of each cell and the arrange menu was
        // almost impossible to open. A point in the gap or on the name strip is
        // "not on a card" for this gesture.
        // 可点击的卡片是"卡片主体"，不是整个单元格：单元格还包含卡片间隙与图片下方的
        // 名称条。旧判断把两者都算作卡片，于是网格铺满后每格只剩最后 `cardGap` 像素是
        // 空白，整理菜单几乎无法呼出。对这一个手势而言，间隙与名称条都算"不在卡片上"。
        var bodyWidth = grid.cellWidth - page.cardGap
        var bodyHeight = page.app ? page.cardSize * page.app.cardScale
                                 : page.cardSize
        if (withinX >= bodyWidth || withinY >= bodyHeight)
            return false
        return row * page.gridColumns + col < page.app.stickers.count
    }

    function _hitTestGrid(sceneX, sceneY) {
        // Collision zones, not "how close to the centre does it feel".
        //
        //   * the middle 40% of a cell (30%..70% on BOTH axes) - SWAP the two cards;
        // * the outer 30% of a cell on EITHER axis - INSERT, on the horizontal or vertical
        // edge the
        // cursor is nearest to. The cell includes the inter-card gap, so "between two cards"
        // and "at the
        //     edge of a card" are one and the same zone;
        // * past the last card - insert at the end; above/left of the content - insert at the
        // beginning.
        //
        // Every position therefore resolves to exactly one of the two gestures, which is what
        // makes the
        // insert indicator appear every time the cursor is near a boundary instead of only
        // sometimes.
        // 碰撞区，而不是"感觉离中心多近"。
        //
        //   * 单元格中间 40%（两个轴都取 30%..70%）→ "交换"两张卡片；
        //   * 任一轴落在单元格外侧 30% → "插入"，画在光标最近的那条水平或竖直边上。单元格包含卡片间间隙，
        //     因此"两张卡片之间"与"卡片边缘"是同一个区；
        //   * 越过最后一张 → 插到最后；位于内容之上/之左 → 插到最前。
        //
        // 于是每个位置都恰好解析为两种手势之一——这正是"光标靠近边界时插入指示条每次都出现"的原因。
        var scene = page.Window.window ? page.Window.window.contentItem : null
        if (!scene || !page.app || !page.app.stickers)
            return
        var count = page.app.stickers.count
        if (count <= 0) {
            page.dropIndex = -1
            return
        }
        var p = grid.mapFromItem(scene, sceneX, sceneY)
        var cellW = grid.cellWidth
        var cellH = grid.cellHeight
        var cols = page.gridColumns
        // Margin is counted ONCE, by `contentX`/`contentY`: a GridView with a margin reports
        // `contentX === -leftMargin` at the start.
        // margin 只由 `contentX`/`contentY` 计入一次：带 margin 的 GridView 在起点时 `contentX === -leftMargin`。
        var cx = p.x + grid.contentX
        var cy = p.y + grid.contentY
        if (cx < 0 || cy < 0) {
            page.dropIndex = 0
            page.dropAfter = false
            page.dropVertical = false
            page.dropMode = "insert"
            return
        }
        var col = Math.floor(cx / cellW)
        var row = Math.floor(cy / cellH)
        var index = row * cols + col
        if (index >= count) {
            page.dropIndex = count - 1
            page.dropAfter = true
            page.dropVertical = false
            page.dropMode = "insert"
            return
        }
        var fx = (cx - col * cellW) / cellW
        var fy = (cy - row * cellH) / cellH
        var horizontalEdge = fx < page.insertBand || fx > 1 - page.insertBand
        var verticalEdge = fy < page.insertBand || fy > 1 - page.insertBand
        page.dropIndex = index
        if (!horizontalEdge && !verticalEdge) {
            page.dropAfter = false
            page.dropVertical = false
            page.dropMode = "swap"
            return
        }
        // Both bands can be hit at a corner; the axis whose edge is CLOSEST wins, so a corner
        // reads as
        // "top" or "left" rather than flipping back and forth.
        // 角落会同时命中两条带；由"更近的那条边"决定，使角落读作"上"或"左"，而不是来回跳。
        var distanceX = Math.min(fx, 1 - fx)
        var distanceY = Math.min(fy, 1 - fy)
        if (distanceY <= distanceX) {
            page.dropVertical = true
            page.dropAfter = fy > 0.5
        } else {
            page.dropVertical = false
            page.dropAfter = fx > 0.5
        }
        page.dropMode = "insert"
    }

    function _hitTestMasonry(sceneX, sceneY) {
        // The same collision zones as the grid, on a card instead of a cell: the middle 40%
        // swaps, the
        // outer 30% inserts on the nearest edge. Cards are stacked with a gap between them,
        // and that gap is
        // inside the outer band, so dropping BETWEEN two text cards is an insert rather than a
        // no-op.
        // 与网格相同的碰撞区，只是作用在卡片而不是单元格上：中间 40% 交换，外侧 30% 按最近的边插入。卡片之间
        // 留有间隙，而该间隙落在外侧带内，因此在两张文字卡之间放下是"插入"而不是空操作。
        var scene = page.Window.window ? page.Window.window.contentItem : null
        if (!scene || !page.app || !page.app.stickers)
            return
        var p = masonryRow.mapFromItem(scene, sceneX, sceneY)
        var column = masonryRow.childAt(p.x, p.y)
        if (!column) {
            var best = null
            var bestDistance = -1
            for (var i = 0; i < masonryRow.children.length; i++) {
                var candidate = masonryRow.children[i]
                var dx = 0
                if (p.x < candidate.x)
                    dx = candidate.x - p.x
                else if (p.x > candidate.x + candidate.width)
                    dx = p.x - (candidate.x + candidate.width)
                if (bestDistance < 0 || dx < bestDistance) {
                    bestDistance = dx
                    best = candidate
                }
            }
            column = best
        }
        if (!column) {
            page.dropIndex = -1
            page.dropMode = "insert"
            return
        }
        var local = column.mapFromItem(masonryRow, p.x, p.y)
        var cards = column.children
        var index = -1
        var after = true
        var mode = "insert"
        var vertical = true
        for (var c = 0; c < cards.length; c++) {
            var child = cards[c]
            if (local.y < child.y + child.height) {
                index = child.modelRow
                var fx = (local.x - child.x) / Math.max(1, child.width)
                var fy = (local.y - child.y) / Math.max(1, child.height)
                var horizontalEdge = fx < page.insertBand || fx > 1 - page.insertBand
                var verticalEdge = fy < page.insertBand || fy > 1 - page.insertBand
                if (horizontalEdge && verticalEdge) {
                    // Nearest edge wins, exactly as in the grid.
                    // 最近的那条边胜出，与网格一致。
                    if (Math.min(fy, 1 - fy) <= Math.min(fx, 1 - fx)) {
                        vertical = true
                        after = fy > 0.5
                    } else {
                        vertical = false
                        after = fx > 0.5
                    }
                    mode = "insert"
                } else if (horizontalEdge) {
                    vertical = false
                    after = fx > 0.5
                    mode = "insert"
                } else if (verticalEdge) {
                    vertical = true
                    after = fy > 0.5
                    mode = "insert"
                } else {
                    mode = "swap"
                    after = false
                    vertical = false
                }
                break
            }
        }
        if (index < 0 && cards.length > 0) {
            index = cards[cards.length - 1].modelRow
            after = true
            mode = "insert"
            vertical = true
        }
        page.dropIndex = index
        page.dropAfter = after
        page.dropVertical = vertical
        page.dropMode = mode
    }

    // A text group renders as masonry columns; everything else is the grid.
    // 文字分组渲染为瀑布流列；其余都是网格。
    readonly property bool isTextGroup: {
        if (!page.app || page.app.groups.currentId < 0)
            return false
        return page.app.groups.typeOf(page.app.groups.currentId) === "text"
    }

    // Reordering only makes sense inside one group without a search filter, and
    // never while the check badges are active. Written against reactive
    // properties rather than `canReorder()`: a slot call in a binding evaluates
    // once and never re-evaluates, which left the drag dead.
    // 重排只在无搜索过滤的单个分组内有意义，且在勾选角标激活时绝不进行。这里用可响应
    // 属性而非 `canReorder()`：绑定里的槽调用只求值一次、永不重估，曾让拖拽完全失效。
    readonly property bool reorderEnabled: {
        if (!page.app || page.editMode)
            return false
        return page.app.groups.currentId >= 0 && page.app.keyword === ""
    }

    // The All view has no concrete group to reorder into, but a card can still be
    // picked up and carried as a floating preview. `dragEnabled` is therefore a
    // separate gate from `reorderEnabled`: All permits the first and forbids the
    // second.
    // "全部"没有可重排到的具体分组，但卡片仍可以被拿起并作为悬浮预览跟随光标。
    // 因此 `dragEnabled` 是独立于 `reorderEnabled` 的门：全部允许前者、禁止后者。
    readonly property bool allView: !page.app || page.app.groups.currentId < 0
    readonly property bool dragEnabled: {
        if (!page.app || page.editMode)
            return false
        return page.reorderEnabled || page.allView
    }

    // The viewport width feeds the text packer, debounced: a resize storm from
    // dragging the window edge must trigger one packing pass, like the
    // original's 150 ms debounce.
    // 视口宽度供给文字摊列器，带防抖：拖拽窗口边缘引发的 resize 风暴只应触发一次
    // 摊列，如同原版的 150 ms 防抖。
    onWidthChanged: viewportTimer.restart()
    Component.onCompleted: if (page.app) page.app.setViewportWidth(page.width)

    // Keep the floating preview alive while a drag is in progress.
    //
    // The preview window hides itself when no position report arrives for a few hundred
    // milliseconds, which is
    // what stops a preview left behind by a dead gesture from freezing on screen forever. But
    // a user who HOLDS
    // a card still also stops reporting, and the preview must not vanish under their cursor -
    // so the page
    // repeats the last position for as long as a drag is open. When the drag really dies (the
    // delegate is
    // destroyed, the grab is lost) nothing stops this timer, `dragStickerId` returns to -1 and
    // the heartbeat
    // ends with it.
    // 拖拽进行期间让悬浮预览保持存活。
    //
    // 预览窗在数毫秒没有收到位置报告时会自行隐藏，这正是"死掉的手势不会把预览永久冻在屏幕上"的机制。但用户
    // "按住卡片不动"时同样不再报告位置，而预览不能在他光标下消失——因此页面在拖拽打开期间重复发送最后的位置。
    // 当拖拽真正死掉（委托被销毁、抓取丢失）时，`dragStickerId` 回到 -1，心跳随之停止。
    Timer {
        id: dragHeartbeat
        interval: 120
        repeat: true
        // Nothing to call any more: the ghost reads `dragScenePoint`, so keeping the drag open is
        // enough.
        // 不再需要调用任何东西：幽灵读取 `dragScenePoint`，因此"拖拽仍然打开"就足够了。
        running: false
    }

    // Keep the SCROLL POSITION across a library reload.
    //
    // Reordering a card goes through the store and then notifies "library", which reloads the
    // sticker model.
    // A `GridView`/`ListView` resets `contentY` when its model is replaced, so dropping a card
    // anywhere but
    // the first row teleported the view back to the top - the reported "after swapping
    // positions the page
    // jumps back to the very top". Remembering the offset and re-applying it on the next
    // event-loop turn is
    // what makes a reorder feel like the card moved and nothing else did.
    // 让"素材库重载"不丢失滚动位置。
    //
    // 重排一张卡片会经存储层修改并通知 "library"，随后重载贴纸模型。`GridView`/`ListView` 在模型被替换时
    // 会重置 `contentY`，因此在第一行之外的任何地方放下卡片都会把视图瞬移回顶部——正是被报告的"调换位置后
    // 页面默认回到最顶端"。记住偏移量并在下一个事件循环回合重新应用，才让"重排"读起来是卡片动了、别的没动。
    property real pendingScrollY: -1
    property real pendingScrollX: 0
    Timer {
        id: viewportTimer
        interval: 150
        onTriggered: if (page.app) page.app.setViewportWidth(page.width)
    }
    Connections {
        target: page.app
        // BEFORE the models are replaced: read the offset while it is still real.
        // 在模型被替换"之前"读取偏移，此时它还是真实的。
        function onLibraryAboutToChange() {
            // A model reload destroys the delegate that owns the in-flight drag, so its
            // `dragEnded` never arrives. Reset the page's drag state FIRST, even when a
            // scroll restore is already pending for this reload.
            // 模型重载会销毁持有进行中拖拽的委托，因此它永远收不到 `dragEnded`。先重置页面的
            // 拖拽状态，即使本次重载已经有待恢复的滚动位置也一样。
            page.abortDrag()
            if (page.pendingScrollY >= 0)
                return
            var view = page.isTextGroup ? masonry : grid
            page.pendingScrollY = view.contentY
            page.pendingScrollX = view.contentX
            scrollRestorer.restart()
        }
    }
    Timer {
        id: scrollRestorer
        interval: 0
        onTriggered: {
            if (page.pendingScrollY < 0)
                return
            var view = page.isTextGroup ? masonry : grid
            var minY = -view.topMargin
            var maxY = Math.max(minY, view.contentHeight - view.height
                                       + view.bottomMargin)
            var maxX = Math.max(0, view.contentWidth - view.width)
            view.contentY = Math.max(minY, Math.min(page.pendingScrollY, maxY))
            view.contentX = Math.max(0, Math.min(page.pendingScrollX, maxX))
            page.pendingScrollY = -1
        }
    }

    // A group switch drops edit mode and any in-flight drag, matching the
    // original grid's per-group selection.
    // 切换分组会退出编辑模式并丢弃进行中的拖拽，与原版网格按分组的选择一致。
    Connections {
        target: page.app ? page.app.groups : null
        function onChanged() {
            page.exitEditMode()
            page.dragStickerId = -1
            page.dropIndex = -1
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // ---- card grid (image groups and the All view) ---------------------
        GridView {
            id: grid
            // Named so a check can map card coordinates and deliver real mouse events to the sweep.
            // 命名使检查能映射卡片坐标并向扫选投递真实鼠标事件。
            objectName: "stickerGrid"
            visible: !page.isTextGroup
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            model: page.app ? page.app.stickers : null
            // The cell is one gap larger than the card on every side, so the
            // grid's margins come from `gridMargin` and the gaps from `cardGap`.
            // The `app` guards keep the bindings valid while the page is still
            // being constructed.
            // 单元格每侧比卡片大出一个间隙，因此网格边距来自 `gridMargin`，间隙来自
            // `cardGap`。`app` 防护使绑定在页面仍在构建时保持有效。
            cellWidth: (page.app ? page.cardSize * page.app.cardScale
                                 : page.cardSize) + page.cardGap
            cellHeight: (page.app ? page.cardSize * page.app.cardScale
                                  : page.cardSize) + page.nameHeight + page.cardGap
            leftMargin: page.gridMargin
            topMargin: page.gridMargin
            rightMargin: page.gridMargin
            bottomMargin: page.gridMargin
            boundsBehavior: Flickable.StopAtBounds
            // NO FLICKING WHILE EDITING.
            //
            // This is the bug that made drag-selection feel broken in two ways at once. A
            // `GridView` is a
            // `Flickable`, and a `Flickable` steals a press-and-drag once it passes its
            // threshold - so
            // dragging across cards scrolled the PAGE instead of painting the selection, and
            // the few
            // events the sweep did receive arrived after the steal, which reads as "does not
            // follow the
            // pointer".
            //
            // In edit mode a press can only mean "select", and there is no second gesture to
            // disambiguate against, so the flick is simply switched off. The wheel still scrolls
            // (`WheelHandler` below is unaffected by `interactive`), which is how a list this
            // dense is
            // scrolled anyway once a drag belongs to selection.
            // 编辑时不可滑动。
            //
            // 这正是让拖动选择以两种方式同时失效的那个缺陷。`GridView` 是 `Flickable`，而 `Flickable`
            // 一旦超过阈值就会抢走按下拖动——于是跨卡片拖动滚的是"页面"而不是涂抹选择，而扫选真正收到
            // 的那少数事件都在被抢之后才到，读起来就是"不跟手"。
            //
            // 编辑模式下按下只可能表示"选择"，也没有第二种手势需要消歧，因此直接关掉滑动。滚轮仍可滚动
            // （下方的 `WheelHandler` 不受 `interactive` 影响）——而当拖动被划归选择之后，滚轮本来就是
            // 这种密集列表的滚动方式。
            // NO page dragging, in any mode.
            //
            // Dragging empty space used to scroll the page, which made every "I meant to drag
            // a card but
            // started a pixel off it" move the whole library instead - and near the edges of
            // the window the
            // flick fought the drop indicator. Scrolling is the wheel's job here (the
            // `WheelHandler` below is
            // unaffected by `interactive`), plus the scroll bar, so nothing is lost: the page
            // is not a
            // document to be panned.
            // 任何模式下都"不允许"拖动整页。
            //
            // 拖动空白过去会滚动页面，于是每一次"想拖卡片但起点偏了一个像素"都变成移动整个素材库——在窗口边缘
            // 这种滑动还会与放置指示互相打架。这里的滚动交给滚轮（下方的 `WheelHandler` 不受 `interactive`
            // 影响）与滚动条，因此没有损失：这一页不是需要平移的文档。
            interactive: false
            // A drag belongs to the user, not to a wheel animation that happens to be running.
            // 拖动属于用户，不属于恰好还在运行的滚轮动画。
            onMovementStarted: gridScroll.stop()
            // SMOOTH wheel scrolling.
            //
            // The handler used to assign `contentY` directly, so one notch jumped the grid by
            // the whole
            // `angleDelta` (120 px) inside a single frame. The position was right and the
            // motion was
            // jarring: on a library taller than the window it reads as the page teleporting,
            // and a quick
            // burst of notches arrives as a series of discrete jumps rather than as scrolling.
            //
            // It now animates to the target with an out-cubic curve, restarting from the
            // CURRENT position
            // on every event, so consecutive notches merge into one continuous motion and the
            // distance per
            // notch is unchanged - only the interpolation is new. `cancelFlick` first, because
            // a wheel
            // arriving during a drag-flick would otherwise fight the flick's velocity.
            // 平滑滚轮滚动。
            //
            // 该处理器过去直接赋值 `contentY`，于是"一格"滚轮在一帧之内就跳完整个 `angleDelta`（120px）。
            // 位置是对的，运动却刺眼：在比窗口更高的素材库上，这读作页面瞬移；而快速连滚几格是一连串离散
            // 跳跃，而不是滚动。
            //
            // 现在它以 out-cubic 曲线动画到目标，且每次事件都从"当前位置"重启，因此连续几格会连成一次连续
            // 运动，每格的距离不变——新增的只有插值。先调 `cancelFlick`，否则在一次拖动惯性中到达的滚轮会
            // 与惯性速度互相角力。
            WheelHandler {
                acceptedModifiers: Qt.NoModifier
                onWheel: function (event) {
                    // The valid range STARTS at `-topMargin` (a GridView with margins rests
                    // there, measured: contentY = -8 on launch), not at 0. Clamping to 0 made
                    // the first upward notch move the content DOWN by 8 px, and the real top
                    // and bottom margin were unreachable.
                    // 有效区间的"起点"是 `-topMargin`（带边距的 GridView 就停在那里，实测启动即
                    // contentY = -8），而不是 0。夹到 0 会让顶部向上滚一格时内容反而向下跳 8 像素，
                    // 而真正的顶部与底部边距永远到不了。
                    var min = -grid.topMargin
                    var max = Math.max(min, grid.contentHeight - grid.height
                                            + grid.bottomMargin)
                    // One notch travels `angleDelta * sensitivity`: the platform decides the
                    // impulse, the
                    // setting decides how far it carries. Guarded, because the page is
                    // evaluated while
                    // `app` may still be unset.
                    // 一格行进 `angleDelta * 灵敏度`：平台给出冲量，设置决定它走多远。带防护，因为页面
                    // 求值时 `app` 可能尚未赋值。
                    var step = event.angleDelta.y
                               * (page.app ? page.app.scrollSensitivity : 1.0)
                    var target = Math.max(min, Math.min(max, grid.contentY - step))
                    grid.cancelFlick()
                    gridScroll.stop()
                    gridScroll.to = target
                    gridScroll.start()
                    event.accepted = true
                }
            }
            NumberAnimation {
                id: gridScroll
                target: grid
                property: "contentY"
                duration: theme.uiMetrics.uiWheelScrollMs
                easing.type: Easing.OutCubic
            }
            ScrollBar.vertical: UiScrollBar {
                policy: ScrollBar.AsNeeded
                contentItem: Rectangle {
                    implicitWidth: 6
                    radius: 3
                    color: parent.pressed ? theme.scrollbarHover : theme.scrollbar
                }
            }

            // ---- drag to select, in edit mode ---------------------------
            //
            // A press on a card latches that card's state, and every card the cursor then crosses
            // is set TO that state - so a drag starting on an unselected card SELECTS the cards it
            // crosses, and one starting on a selected card DESELECTS them.
            //
            // # Why this is an overlay that only exists DURING the drag
            //
            // `tests/probe_drag_delivery.py` measures what Qt actually does, and both facts matter:
            //
            //     press inside card A, then move across into card B
            //       A received 1 press, 3 moves, and 0 RELEASES
            //       B received 3 moves
            //
            // A card's own `MouseArea` receives position changes only while the cursor is INSIDE
            // that card, so per-card handling cannot continue a sweep across a neighbour. And an
            // overlay that is enabled in edit mode ALWAYS swallows the press, which broke plain
            // single-click selection the first time this was attempted.
            //
            // Enabling it only once a sweep has begun satisfies both: the press and any plain
            // click reach the card (the overlay is disabled), and from then on the overlay - which
            // never loses the gesture - sees every move across every card. The grid cannot steal
            // those moves, because the overlay is above it and holding the grab; that is what
            // stops a drag from scrolling the page.
            //
            // 编辑模式下拖拽选择。
            //
            // 按下一张卡片会锁定该卡片的状态，此后光标掠过的每一张都被设"成"该状态——因此从"未选中"
            // 卡片开始的拖拽会"选中"它掠过的卡片，而从"已选中"卡片开始的拖拽会"取消选中"。
            //
            // # 为什么这是一个"只在拖拽期间存在"的覆盖层
            //
            // `tests/probe_drag_delivery.py` 实测了 Qt 的真实行为，两个事实都要紧：
            //
            //     在卡片 A 内按下，然后向右移动进入卡片 B
            //       A 收到 1 次按下、3 次移动、以及 0 次"释放"
            //       B 收到 3 次移动
            //
            // 卡片自身的 `MouseArea` 只在光标"位于该卡片内"时收到位置变化，因此逐卡片的处理无法越过
            // 邻卡继续扫选。而在编辑模式下"始终启用"的覆盖层会吞掉按下——第一次尝试时它就是这样彻底
            // 破坏了普通单击选中。
            //
            // 只在扫选开始后才启用它同时满足两者：按下与任何普通单击都能到达卡片（此时覆盖层被禁用），
            // 此后覆盖层——它永不丢失手势——能看到跨过每一张卡片的每一次移动。网格无法抢走这些移动，
            // 因为覆盖层在它之上并持有抓取；这正是阻止拖拽滚动页面的原因。
            MouseArea {
                id: sweepArea
                anchors.fill: parent
                // Disabled until a card reports that a sweep has started, so it is transparent to
                // ordinary clicks. See the block comment above for why this cannot simply be
                // `enabled: page.editMode`.
                // 在卡片报告扫选开始之前保持禁用，因此对普通单击透明。为什么不能直接写
                // `enabled: page.editMode`，见上方块注释。
                enabled: page.sweepActive
                acceptedButtons: Qt.LeftButton
                // The cursor must not leave the card while the button is held, or the moves stop
                // arriving here and the sweep dies at the first cell boundary.
                // 按住按钮时鼠标不得离开卡片，否则移动不再到达此处，扫选会在第一个单元格边界处中断。
                preventStealing: true

                // The state to apply to every card the sweep crosses, latched at press time.
                // 应用到每次掠过卡片的状态，在按下时锁定。
                property bool sweepTo: true

                function applyAt(px, py) {
                    if (!page.app || !grid.model)
                        return
                    // Same content-coordinate rule as `page.sweepAt`: these are VIEWPORT
                    // coordinates
                    // and `indexAt` wants content ones, so the offsets must be added or a scrolled
                    // grid resolves every point to a row near the top.
                    // 与 `page.sweepAt` 相同的内容坐标规则：这里是"视口"坐标而 `indexAt` 要"内容"坐标，
                    // 因此必须加上偏移，否则滚动后的网格会把每个点都解析成靠近顶部的一行。
                    var index = grid.indexAt(px + grid.contentX, py + grid.contentY)
                    if (index < 0)
                        return
                    page.applySweepRange(index)
                }

                onPositionChanged: function (mouse) {
                    if (page.sweepActive)
                        applyAt(mouse.x, mouse.y)
                }

                onReleased: {
                    page.endSweep()
                }
                onCanceled: {
                    page.endSweep()
                }

                // The wheel belongs to the grid, not to the sweep.
                // 滚轮属于网格，不属于扫选。
                onWheel: function (wheel) {
                    wheel.accepted = false
                }
            }
            // `required property`, then hands them to a `StickerCard` as
            // ordinary bindings. The wrapper is not optional: Qt initialises
            // `required property` only on the delegate itself, and a card with
            // plain properties alone renders blank with no warning.
            // 委托是一个内联 `Item`，把模型角色声明为 `required property`，随后作为
            // 普通绑定交给 `StickerCard`。包装不是可选的：Qt 只对委托"自身"初始化
            // `required property`，而只有普通属性的卡片会以零警告渲染为空白。
            delegate: Item {
                id: cardSlot
                required property int index
                required property int modelRow
                required property int stickerId
                required property string name
                required property string source
                required property bool isText
                required property string textContent
                required property bool isSelected

                width: page.app ? page.cardSize * page.app.cardScale
                                 : page.cardSize
                height: (page.app ? page.cardSize * page.app.cardScale
                                  : page.cardSize)
                        + page.nameHeight

                StickerCard {
                    id: cardBody
                    anchors.top: parent.top
                    anchors.horizontalCenter: parent.horizontalCenter
                    app: page.app
                    // Only the grid feeds a band; a card's y here is in its content space.
                    // 只有网格提供区间；这里的卡片 y 处于其内容空间中。
                    activeIds: page.activeAnimIds
                    stickerId: cardSlot.stickerId
                    name: cardSlot.name
                    source: cardSlot.source
                    isText: cardSlot.isText
                    textContent: cardSlot.textContent
                    highlightKeyword: page.app ? page.app.keyword : ""
                    isSelected: cardSlot.isSelected
                    cardSize: page.app ? page.cardSize * page.app.cardScale
                                       : page.cardSize
                    nameFontSize: page.app ? page.app.nameFontSize : 11
                    showName: page.app ? page.app.showNames : true
                    textLimitSingle: page.app ? page.app.textLimitSingle : 100
                    textLimitMulti: page.app ? page.app.textLimitMulti : 200
                    editMode: page.editMode
                    reorderEnabled: page.reorderEnabled
                    dragEnabled: page.dragEnabled
                    dragStickerId: page.dragStickerId
                    // The animator decodes from a FILESYSTEM path, not from the
                    // `file://` URL the Image shows. Without this binding the
                    // path stays empty and every GIF plays as a still.
                    // 动画器从"文件系统路径"解码，而非 Image 显示的 `file://` URL。
                    // 缺了这条绑定，路径恒为空，每个 GIF 都只会显示静态帧。
                    path: page.app.filePathOf(cardSlot.stickerId)
                    positionRoot: page.Window.window
                                 ? page.Window.window.contentItem : null

                    onActivated: function (id) { page.app.sendSticker(id) }
                    onDragStarted: function (id, sx, sy, previewUrl) {
                        page.dragStickerId = id
                        page.dragSceneX = sx
                        page.dragSceneY = sy
                        page.dragCardWidth = cardSlot.width
                        page.dragCardHeight = cardSlot.height
                        page.dragPreviewUrl = previewUrl
                        page.dragMediaUrl = cardSlot.source
                        page.dragIsText = cardSlot.isText
                        page.dragText = cardSlot.textContent
                        page.dragAnimated = cardBody.animated
                                || cardSlot.source.toLowerCase().endsWith(".gif")
                        page.dragAspect = cardBody.mediaAspect
                        if (page.app)
                            page.app.logDrag("started id=" + id
                                             + " all=" + page.allView)
                    }
                    onDragMoved: function (id, sx, sy) {
                        page.updateDragMove(sx, sy)
                    }
                    onDragEnded: function (id, sx, sy) {
                        // Recompute from the RELEASE point, not from whatever the last move
                        // event left:
                        // a fast drag otherwise finishes on a stale target, which is the reported
                        // "insert works purely by luck".
                        // 用"松开点"重新计算，而不是沿用最后一次移动事件留下的目标：否则快速拖拽会落在
                        // 过期的目标上——这正是被报告的"插入纯靠运气"。
                        page.updateDropTarget(sx, sy)
                        page.finishDrag()
                    }
                    // The card was destroyed (or its grab cancelled) before a release:
                    // clear the drag state instead of freezing the preview.
                    // 卡片在释放之前被销毁（或其抓取被取消）：清除拖拽状态，而不是把预览冻住。
                    onDragAborted: function (id) { page.abortDrag() }
                    onExternalDragRequested: function (id) {
                        page.app.startFileDrag(id)
                    }
                    onContextRequested: function (id, sx, sy) {
                        cardMenu.openFor(id, sx, sy)
                    }
                    onSweepBegin: function (id) { page.beginSweep(id) }
                    onSweepApply: function (id) { page.applySweep(id) }
                    onSweepAt: function (sceneX, sceneY) { page.sweepAt(sceneX, sceneY) }
                    onSweepEnd: { page.endSweep() }
                }

                // The insert indicator: a 3px accent bar on the leading or
                // trailing edge of the drop target, the grid-mode counterpart of
                // the original's separator line.
                // 插入指示条：放置目标前缘或后缘上的 3px 强调色竖条，是原版分界线的
                // 网格模式对应物。
                // The SWAP gesture marks the whole card with FOUR EDGE STRIPS, never a filled
                // rectangle.
                //
                // The first version used `Rectangle { color: "transparent"; border... }` and
                // was reported as
                // "the card turned all white": a single rectangle whose fill is transparent
                // still reads as a
                // surface, and any styling slip (or a border drawn at a fractional device
                // pixel on a large
                // DPI) turns it into a white slab over the picture. Four strips cannot fill
                // anything.
                // `swap` 手势用"四条边"标出整张卡片，绝不用填充矩形。
                //
                // 第一版是 `Rectangle { color: "transparent"; border... }`，被报告为"卡片直接变成全白"：一个
                // 填充透明的单一矩形读起来仍像一块表面，任何样式失误（或在高 DPI 下按小数像素画出的边框）都会
                // 让它变成盖住图片的白块。四条细条不可能填充任何东西。
                Item {
                    anchors.fill: parent
                    visible: page.dropMode === "swap"
                             && page.dropIndex === cardSlot.modelRow
                             && page.dragStickerId >= 0
                             && page.dragStickerId !== cardSlot.stickerId

                    Rectangle {
                        width: 2
                        height: parent.height
                        color: theme.uiColors.foreground
                        anchors.left: parent.left
                    }
                    Rectangle {
                        width: 2
                        height: parent.height
                        color: theme.uiColors.foreground
                        anchors.right: parent.right
                    }
                    Rectangle {
                        width: parent.width
                        height: 2
                        color: theme.uiColors.foreground
                        anchors.top: parent.top
                    }
                    Rectangle {
                        width: parent.width
                        height: 2
                        color: theme.uiColors.foreground
                        anchors.bottom: parent.bottom
                    }
                }

            }

            // Placeholder shown when the group is empty, so an empty group never
            // looks like a rendering failure.
            // 分组为空时显示的占位，使空分组不会看起来像渲染失败。
            Label {
                anchors.centerIn: parent
                visible: (page.app === undefined || page.app === null
                          || page.app.stickers === undefined)
                         ? false
                         : page.app.stickers.count === 0
                text: (page.app === undefined || page.app === null)
                      ? ""
                      : (page.app.keyword !== ""
                         ? page.app.trE("no_search_result", page.app.languageEpoch)
                         : page.app.trE("empty_image_group", page.app.languageEpoch))
                color: theme.textMuted
                font.pixelSize: theme.fontSizeBody
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                width: Math.min(page.width - 40, 360)
            }
        }

        // ---- text masonry (text groups) ------------------------------------
        //
        // One shared Flickable over a Row of Columns: all columns scroll
        // together, as the original's masonry did. The per-column models are
        // Python proxies filtering the sticker model by the store's column
        // index.
        // 一个共享 Flickable 覆盖一 Row of Columns：所有列一起滚动，如同原版的瀑布流。
        // 每列模型是按存储层列号过滤贴纸模型的 Python 代理。
        Flickable {
            id: masonry
            objectName: "textMasonry"
            visible: page.isTextGroup
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: masonryRow.width + 2 * page.gridMargin
            contentHeight: masonryRow.height + 2 * page.gridMargin
            boundsBehavior: Flickable.StopAtBounds
            // Same rule as the grid: a drag in edit mode belongs to the selection, not to the
            // scroll.
            // 与网格同一条规则：编辑模式下的拖动属于选择，不属于滚动。
            // NO page dragging, in any mode.
            //
            // Dragging empty space used to scroll the page, which made every "I meant to drag
            // a card but
            // started a pixel off it" move the whole library instead - and near the edges of
            // the window the
            // flick fought the drop indicator. Scrolling is the wheel's job here (the
            // `WheelHandler` below is
            // unaffected by `interactive`), plus the scroll bar, so nothing is lost: the page
            // is not a
            // document to be panned.
            // 任何模式下都"不允许"拖动整页。
            //
            // 拖动空白过去会滚动页面，于是每一次"想拖卡片但起点偏了一个像素"都变成移动整个素材库——在窗口边缘
            // 这种滑动还会与放置指示互相打架。这里的滚动交给滚轮（下方的 `WheelHandler` 不受 `interactive`
            // 影响）与滚动条，因此没有损失：这一页不是需要平移的文档。
            interactive: false
            // A drag belongs to the user, not to a wheel animation that happens to be running.
            // 拖动属于用户，不属于恰好还在运行的滚轮动画。
            onMovementStarted: masonryScroll.stop()
            // Smooth wheel scrolling, identical to the grid's: same curve, same token, same
            // restart-from-
            // here behaviour so a burst of notches merges into one glide. `cancelFlick` first,
            // for the same
            // reason as the grid.
            // 平滑滚轮滚动，与网格完全相同：同一条曲线、同一个令牌、同样"从当前位置重启"的行为，使连续几格
            // 合成一次滑行。先调 `cancelFlick`，理由同网格。
            WheelHandler {
                acceptedModifiers: Qt.NoModifier
                onWheel: function (event) {
                    var min = -masonry.topMargin
                    var max = Math.max(min, masonry.contentHeight - masonry.height
                                            + masonry.bottomMargin)
                    // Same scaling rule as the grid.
                    // 与网格相同的缩放规则。
                    var step = event.angleDelta.y
                               * (page.app ? page.app.scrollSensitivity : 1.0)
                    var target = Math.max(min, Math.min(max, masonry.contentY - step))
                    masonry.cancelFlick()
                    masonryScroll.stop()
                    masonryScroll.to = target
                    masonryScroll.start()
                    event.accepted = true
                }
            }
            NumberAnimation {
                id: masonryScroll
                target: masonry
                property: "contentY"
                duration: theme.uiMetrics.uiWheelScrollMs
                easing.type: Easing.OutCubic
            }
            ScrollBar.vertical: UiScrollBar {
                policy: ScrollBar.AsNeeded
                contentItem: Rectangle {
                    implicitWidth: 6
                    radius: 3
                    color: parent.pressed ? theme.scrollbarHover : theme.scrollbar
                }
            }

            Row {
                id: masonryRow
                x: page.gridMargin
                y: page.gridMargin
                spacing: page.cardGap

                Repeater {
                    model: page.isTextGroup && page.app
                           ? page.app.textColumnCount : 0

                    delegate: Column {
                        id: masonryColumn
                        required property int index

                        spacing: page.cardGap

                        Repeater {
                            model: page.app
                                   ? page.app.textColumnModel(masonryColumn.index)
                                   : null

                            delegate: Item {
                                id: textSlot
                                required property int modelRow
                                required property int stickerId
                                required property string name
                                required property string source
                                required property bool isText
                                required property string textContent
                                required property bool isSelected

                                width: page.app
                                       ? page.app.textColumnWidth(
                                           masonryColumn.index) : 220
                                // Text-card height is not known until the card is
                                // instantiated, so offscreen slots use a cheap
                                // line-count estimate; once the Loader materialises
                                // the real height replaces it. The slot itself is
                                // lightweight, which is what makes thousands of text
                                // stickers affordable.
                                // 文字卡高度要实例化后才知道，因此屏幕外的槽位用便宜的
                                // 行数估算；Loader 具体化后由真实高度替换。槽位本身很轻，
                                // 这才使数千张文字贴纸可承受。
                                readonly property int estimatedHeight: {
                                    var text = textSlot.textContent || ""
                                    var width = Math.max(1, textSlot.width)
                                    var perLine = Math.max(4, Math.floor(width / 16))
                                    var lines = 0
                                    var parts = text.split("\n")
                                    for (var i = 0; i < parts.length; i++)
                                        lines += Math.max(1, Math.ceil(
                                            parts[i].length / perLine))
                                    return Math.min(320, 24 + lines * 20)
                                }
                                height: textLoader.item
                                        ? textLoader.item.height : estimatedHeight

                                Loader {
                                    id: textLoader
                                    anchors.fill: parent
                                    asynchronous: true
                                    // Instantiate only the cards near the viewport.
                                    // 240 px of margin keeps a fast scroll from
                                    // flashing blank cards.
                                    // 只实例化视口附近的卡片。240px 余量避免快速滚动时
                                    // 闪出空白卡。
                                    active: {
                                        var top = masonryRow.y
                                                  + masonryColumn.y + textSlot.y
                                        var viewport = masonry.contentY
                                        var buffer = 240
                                        return top + textSlot.height
                                                   >= viewport - buffer
                                               && top <= viewport + masonry.height
                                                          + buffer
                                    }
                                    sourceComponent: Component {
                                        StickerCard {
                                    id: textCard
                                    anchors.top: parent.top
                                    anchors.horizontalCenter: parent.horizontalCenter
                                    app: page.app
                                    stickerId: textSlot.stickerId
                                    name: textSlot.name
                                    source: textSlot.source
                                    isText: textSlot.isText
                                    textContent: textSlot.textContent
                                    highlightKeyword: page.app ? page.app.keyword : ""
                                    isSelected: textSlot.isSelected
                                    cardWidth: parent.width
                                    textLimitSingle: page.app
                                                     ? page.app.textLimitSingle
                                                     : 100
                                    textLimitMulti: page.app
                                                    ? page.app.textLimitMulti : 200
                                    editMode: page.editMode
                                    reorderEnabled: page.reorderEnabled
                                    dragEnabled: page.dragEnabled
                                    dragStickerId: page.dragStickerId
                                    path: page.app.filePathOf(textSlot.stickerId)
                                    positionRoot: page.Window.window
                                                 ? page.Window.window.contentItem
                                                 : null

                                    onActivated: function (id) {
                                        page.app.sendSticker(id)
                                    }
                                    onDragStarted: function (id, sx, sy, previewUrl) {
                                        page.dragStickerId = id
                                        page.dragSceneX = sx
                                        page.dragSceneY = sy
                                        page.dragCardWidth = textSlot.width
                                        page.dragCardHeight = textSlot.height
                                        page.dragPreviewUrl = previewUrl
                                        page.dragMediaUrl = textSlot.source
                                        page.dragIsText = textSlot.isText
                                        page.dragText = textSlot.textContent
                                        page.dragAnimated = textCard.animated
                                                || textSlot.source.toLowerCase().endsWith(".gif")
                                        page.dragAspect = 1.0
                                        if (page.app)
                                            page.app.logDrag(
                                                "started id=" + id
                                                + " all=" + page.allView)
                                    }
                                    onDragMoved: function (id, sx, sy) {
                                        page.updateDragMove(sx, sy)
                                    }
                                    onDragEnded: function (id, sx, sy) {
                                        // Recompute from the RELEASE point, not from whatever
                                        // the last move event left:
                                        // a fast drag otherwise finishes on a stale target,
                                        // which is the reported
                                        // "insert works purely by luck".
                                        // 用"松开点"重新计算，而不是沿用最后一次移动事件留下的目标：否则快速拖拽会落在
                                        // 过期的目标上——这正是被报告的"插入纯靠运气"。
                                        page.updateDropTarget(sx, sy)
                                        page.finishDrag()
                                    }
                                    // See the grid delegate: a destroyed delegate must not
                                    // leave the page's drag state open.
                                    // 见网格委托：被销毁的委托不得让页面的拖拽状态保持打开。
                                    onDragAborted: function (id) { page.abortDrag() }
                                    onContextRequested: function (id, sx, sy) {
                                        cardMenu.openFor(id, sx, sy)
                                    }
                                    onSweepBegin: function (id) { page.beginSweep(id) }
                                    onSweepApply: function (id) { page.applySweep(id) }
                                    onSweepAt: function (sceneX, sceneY) { page.sweepAt(sceneX, sceneY) }
                                    onSweepEnd: { page.endSweep() }
                                        }
                                    }
                                }

                                // See the grid delegate: `swap` marks the card with four edge
                                // strips (never
                                // a fill), `insert` draws the bar.
                                // 见网格委托：`swap` 用四条边标出卡片（绝不用填充），`insert` 画那条横条。
                                Item {
                                    anchors.fill: parent
                                    visible: page.dropMode === "swap"
                                             && page.dropIndex === textSlot.modelRow
                                             && page.dragStickerId >= 0
                                             && page.dragStickerId
                                                !== textSlot.stickerId

                                    Rectangle {
                                        width: 2
                                        height: parent.height
                                        color: theme.uiColors.foreground
                                        anchors.left: parent.left
                                    }
                                    Rectangle {
                                        width: 2
                                        height: parent.height
                                        color: theme.uiColors.foreground
                                        anchors.right: parent.right
                                    }
                                    Rectangle {
                                        width: parent.width
                                        height: 2
                                        color: theme.uiColors.foreground
                                        anchors.top: parent.top
                                    }
                                    Rectangle {
                                        width: parent.width
                                        height: 2
                                        color: theme.uiColors.foreground
                                        anchors.bottom: parent.bottom
                                    }
                                }

                            }
                        }
                    }
                }
            }

            Label {
                anchors.centerIn: parent
                visible: (page.app === undefined || page.app === null
                          || page.app.stickers === undefined)
                         ? false
                         : page.app.stickers.count === 0
                text: (page.app === undefined || page.app === null)
                      ? ""
                      : page.app.trE("empty_text_group", page.app.languageEpoch)
                color: theme.textMuted
                font.pixelSize: theme.fontSizeBody
            }
        }

        // ---- group bar ----------------------------------------------------
        //
        // The original's bottom tab bar: "全部" first (pinned), then the groups,
        // then a fixed "+" that opens the create menu. Tab style: transparent,
        // hover grey, active accent — the original's `groupTab` QSS.
        // 原版的底部标签栏："全部"在最前（固定），然后是各分组，最后是打开新建菜单的
        // 固定"+"。标签样式：透明、悬停灰、激活强调色——原版的 `groupTab` QSS。
        Rectangle {
            id: groupBarContainer
            Layout.fillWidth: true
            implicitHeight: 44
            color: theme.surface

            Rectangle {
                anchors.top: parent.top
                width: parent.width
                height: 1
                color: theme.borderStrong
            }

            ListView {
                id: groupBar
                anchors.left: parent.left
                anchors.right: addGroupButton.left
                anchors.rightMargin: 4
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: 6
                height: 36
                orientation: ListView.Horizontal
                spacing: 4
                model: page.app ? page.app.groups : null
                boundsBehavior: Flickable.StopAtBounds
                clip: true

                // The bar overflows horizontally once a library has a dozen groups,
                // and a horizontal ListView ignores a vertical wheel. Without this a
                // long bar could only be scrolled by dragging - which is also the
                // gesture that reorders a tab.
                // 分组一多，标签栏就会横向溢出，而横向 ListView 忽略竖向滚轮。没有这段，
                // 长标签栏只能靠拖动滚动——而拖动同时又是一个标签的排序手势。
                WheelHandler {
                    acceptedModifiers: Qt.NoModifier
                    onWheel: function (event) {
                        var limit = Math.max(0, groupBar.contentWidth - groupBar.width)
                        groupBar.contentX = Math.max(0, Math.min(
                            limit, groupBar.contentX - event.angleDelta.y))
                        event.accepted = true
                    }
                }

                delegate: Button {
                    id: groupTab
                    required property int groupId
                    required property string name
                    required property int count
                    required property string groupType
                    required property bool isAll
                    required property bool isBuiltin
                    required property bool isCurrent

                    height: 32
                    text: name
                    // Drag to reorder, click to select. The two gestures share one
                    // mouse area because a click is just a drag that never reached
                    // the threshold: a separate drag-only overlay would have had to
                    // swallow presses and re-emit clicks.
                    // 拖动排序，点击选中。两个手势共用一个鼠标区域，因为一次点击不过是没超过
                    // 阈值的拖动：一个独立的"仅拖动"覆盖层将不得不吞掉按下事件、再补发点击。
                    MouseArea {
                        id: tabMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        property real pressX: 0
                        property bool dragging: false
                        property int dropIndex: -1

                        onPressed: function (mouse) {
                            tabMouse.pressX = tabMouse.mapToItem(
                                        groupBar, mouse.x, mouse.y).x
                            tabMouse.dragging = false
                            tabMouse.dropIndex = -1
                        }
                        onPositionChanged: function (mouse) {
                            if (!tabMouse.pressed)
                                return
                            var point = tabMouse.mapToItem(groupBar, mouse.x, mouse.y)
                            if (!tabMouse.dragging
                                    && Math.abs(point.x - tabMouse.pressX) > 8)
                                tabMouse.dragging = true
                            if (tabMouse.dragging)
                                tabMouse.dropIndex = groupBar.indexAt(point.x + groupBar.contentX,
                                                              point.y + groupBar.contentY)
                        }
                        onReleased: function (mouse) {
                            if (tabMouse.dragging && tabMouse.dropIndex >= 0) {
                                // The "All" tab is pinned at index 0, and the store
                                // orders only the movable groups, so the dropped model
                                // index shifts by one.
                                // "全部"固定在索引 0，而存储层只排列可移动的分组，因此落点的
                                // 模型索引要减一。
                                page.app.reorderGroup(
                                            groupTab.groupId,
                                            Math.max(0, tabMouse.dropIndex - 1))
                            } else if (tabMouse.containsMouse) {
                                page.app.selectGroup(groupTab.groupId)
                            }
                            tabMouse.dragging = false
                            tabMouse.dropIndex = -1
                        }
                        onCanceled: {
                            tabMouse.dragging = false
                            tabMouse.dropIndex = -1
                        }
                    }
                    // Group context menu: rename always, delete for every group
                    // the store lets delete (non-builtin) — the original split.
                    // 分组右键菜单：始终可重命名；删除仅限存储层允许的分组（非内置）
                    // ——与原版一致。
                    MouseArea {
                        anchors.fill: parent
                        acceptedButtons: Qt.RightButton
                        cursorShape: Qt.PointingHandCursor
                        // `popup()` with no arguments opens at the cursor, which
                        // is what the original's context menu did.
                        // 不带实参的 `popup()` 在光标处打开，正是原版右键菜单的行为。
                        onClicked: function (mouse) {
                            groupTabMenu.openFor(groupTab.groupId,
                                                 groupTab.isBuiltin)
                        }
                    }
                    // An explicit `UiToolTip`, not the attached `ToolTip.*` properties.
                    //
                    // The attached form creates a `QtQuick.Controls.Basic` tooltip whose frame
                    // and surface come from that style, and no amount of `QPalette` work made it
                    // belong to this interface. `UiToolTip` draws our own surface, so the hover
                    // preview on a group tab looks like the menus and controls around it.
                    // 显式的 `UiToolTip`，而非附加属性 `ToolTip.*`。
                    //
                    // 附加形式创建的是 `QtQuick.Controls.Basic` 的提示框，其边框与表面来自该
                    // 样式，无论怎么调 `QPalette` 都无法让它属于本界面。`UiToolTip` 自绘表面，
                    // 因此分组标签上的悬停预览与周围的菜单和控件看起来是一套。
                    UiToolTip {
                        text: groupTab.name + "  (" + groupTab.count + ")"
                        visible: tabMouse.containsMouse && groupTab.count > 0
                    }

                    background: Rectangle {
                        // shadcn semantics rather than the original QSS accent: the SELECTED tab is
                        // the solid `primary` pill and hover is the `accent` tint, so the tab bar
                        // shares one monochrome palette with the buttons and fields.
                        //
                        // The original used `theme.accent` (a blue) here, which was the last blue
                        // element left on the screen once the toolbar adopted the shadcn tokens -
                        // it read as an unrelated highlight rather than a selection.
                        // 用 shadcn 语义而不是原 QSS 的强调色：选中的标签是实心 `primary` 胶囊、
                        // 悬停用 `accent` 淡色，使标签栏与按钮、输入框共用同一套单色调色板。
                        //
                        // 原版在此用 `theme.accent`（蓝色），而当工具栏采用 shadcn 令牌后，它是屏幕上
                        // 最后一块蓝色——读起来像一个无关的高亮而不是"选中"。
                        radius: theme.uiMetrics.uiRadiusSm
                        // `selected`, not `primary`: with the low-contrast palette, `primary` is a
                        // calm raised surface, so using it here would have made the ACTIVE tab look
                        // like every other idle control. Selection is the one state allowed to be
                        // high contrast, and that is exactly what makes the tab bar readable at a
                        // glance while the rest of the window stays quiet.
                        // 用 `selected` 而不是 `primary`：在低对比调色板下 `primary` 是安静的抬升表面，
                        // 若用在此处，"当前"标签就会和所有闲置控件长得一样。选中是唯一被允许高对比的
                        // 状态，而这正是让标签栏一眼可读、同时窗口其余部分保持安静的原因。
                        color: groupTab.isCurrent
                               ? theme.uiColors.selected
                               : tabMouse.containsMouse ? theme.uiColors.surface3 : "transparent"
                        Behavior on color {
                            ColorAnimation { duration: theme.uiMetrics.uiAnimationMs }
                        }
                    }
                    contentItem: Label {
                        text: groupTab.text
                        color: groupTab.isCurrent
                               ? theme.uiColors.selectedForeground
                               : theme.uiColors.mutedForeground
                        font.pixelSize: 12
                        font.weight: groupTab.isCurrent ? Font.Medium : Font.Normal
                        verticalAlignment: Text.AlignVCenter
                        horizontalAlignment: Text.AlignHCenter
                        leftPadding: 14
                        rightPadding: 14
                    }
                }
            }

            UiButton {
                id: addGroupButton
                anchors.right: parent.right
                anchors.rightMargin: 6
                anchors.verticalCenter: parent.verticalCenter
                width: 32
                height: 32
                flat: true
                text: "＋"
                // Opens the dialog DIRECTLY. There used to be a two-entry menu here
                // (新建图片分组 / 新建文字分组) whose only job was to answer a question the
                // dialog now answers itself by matching the group the user is looking at.
                // Removing it also removes a click: the menu had no other purpose, and a
                // menu that exists to pick between two items that produce the same dialog is
                // a step the user has to take for nothing.
                // "直接"打开对话框。这里曾有一个两项菜单（新建图片分组 / 新建文字分组），其唯一
                // 作用就是回答一个对话框现在会自行回答的问题——匹配用户正在看的分组。移除它也移除了
                // 一次点击：那个菜单没有别的用途，而一个存在的意义是在两个产生同一对话框的条目之间做
                // 选择的菜单，是让用户白走的一步。
                onClicked: groupDialog.openCreate()

                background: Rectangle {
                    radius: 6
                    color: parent.hovered ? theme.surfaceAlt : "transparent"
                }
                contentItem: Label {
                    text: parent.text
                    color: theme.textMuted
                    font.pixelSize: 16
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
            }
        }
    }

    // RIGHT-CLICK ON BLANK SPACE opens the arrange menu - the whole blank surface, not only
    // the thin gaps
    // between cells.
    //
    // # Why a page-level MouseArea instead of the views' own handlers
    //
    // The first version attached a `TapHandler` to each view and decided with a strict "is a
    // card here?"
    // test. It worked, but only in the strips between cards and below the last row: anywhere a
    // card's own
    // MouseArea claimed - including the name strip under the picture - went to the card menu.
    // The report was
    // "make the blank range bigger: if the cursor is not on any card, right-click should open
    // the arrange
    // menu".
    //
    // So the page owns one handler covering everything, and it DEFERS to the cards: where a
    // card is under
    // the cursor the press is rejected and the card's own menu opens as before. Everywhere
    // else - gaps, the
    // name strip, the empty rows below the last card - the arrange menu opens.
    // 在"空白处"右键打开整理菜单——整块空白表面，而不只是单元格之间那几条细缝。
    //
    // # 为什么用页面级 MouseArea，而不是视图自己的处理器
    //
    // 第一版给每个视图挂了 `TapHandler`，并用严格的"这里有没有卡片"判断。它有效，但只在卡片之间的窄条与
    // 最后一行之下有效：任何被卡片自身 MouseArea 占据的地方——包括图片下方那行名称——右键都进了卡片菜单。
    // 用户的原话是"空白区域判断范围要大一点：只要光标不在任何卡片上，右键就该弹出整理菜单"。
    //
    // 因此由页面拥有一个覆盖全部区域的处理器，并且它对卡片"让路"：光标下有卡片时拒绝这次按下，卡片自己的
    // 菜单照旧打开；其余一切地方——间隙、名称条、最后一张卡片之下的空行——都打开整理菜单。
    MouseArea {
        id: blankArea
        anchors.fill: parent
        acceptedButtons: Qt.RightButton
        onPressed: function (mouse) {
            if (!page.app) {
                mouse.accepted = false
                return
            }
            var scene = page.Window.window ? page.Window.window.contentItem : null
            if (!scene) {
                mouse.accepted = false
                return
            }
            // The group bar owns its own right-clicks.
            // 分组栏拥有它自己的右键。
            if (mouse.y >= page.height - groupBarContainer.height) {
                mouse.accepted = false
                return
            }
            var point = blankArea.mapToItem(scene, mouse.x, mouse.y)
            if (!page.blankMenuAllowed(point.x, point.y)) {
                mouse.accepted = false
                return
            }
            blankMenu.openAt(point.x, point.y)
            mouse.accepted = true
        }
    }

    // THE DRAGGED STICKER, DRAWN IN THIS SCENE.
    //
    // # Why not a separate window any more
    //
    // The floating preview was a top-level `QWidget`. It reported four different failures in a row: a
    // white card (an unpainted widget background), a preview stuck at a random position, a missing
    // preview, and a card-sized light patch left on top of the library. All four are the same thing - a
    // native window drawn by the compositor instead of by this scene - and none of them can happen to an
    // item inside it: no translucency to fall back from, no window manager to hide it, nothing to leave
    // behind when a gesture dies (the item is bound to `dragStickerId`, so it disappears with the drag).
    //
    // The price is that the ghost cannot leave the window, so dragging a sticker into a chat window is not
    // possible from here. That feature was never implemented anyway, and the Ctrl+drag native file drop
    // (`startFileDrag`) still covers "drag this out as a file".
    //
    // 被拖拽的贴纸，绘制在"本场景"内。
    //
    // # 为什么不再用独立窗口
    //
    // 悬浮预览曾是一个顶层 `QWidget`，连续报告了四种失败：白色卡片（控件背景没有被绘制）、预览卡在随机
    // 位置、预览消失、以及在素材库之上留下卡片大小的浅色痕迹。四者是同一件事——一个由合成器而非本场景绘制的
    // 原生窗口——而场景内的元素不可能发生其中任何一种：没有会回退成白色的透明性、没有会隐藏它的窗口管理器、
    // 手势死掉时也没有任何东西留下（该元素绑定到 `dragStickerId`，随拖拽一起消失）。
    //
    // 代价是幽灵无法离开窗口，因此"把贴纸拖进聊天窗口"在这里做不到。该功能本来也未实现，而 Ctrl+拖动的
    // 原生文件拖出（`startFileDrag`）仍然覆盖了以文件形式拖出去的需求。
    Item {
        id: dragGhost
        objectName: "dragGhost"
        visible: page.dragStickerId >= 0 && !page.externalDragInProgress
        z: 900
        // A square slot around a 2:1 GIF reads as a white card with a green band.
        // The ghost takes the sticker's own aspect inside the same box, so the
        // picture fills it and the proportions are unchanged; text cards keep the
        // slot they were laid out in.
        // 2:1 的 GIF 放在方形槽位里会读成"白卡 + 一条绿带"。悬浮卡片在同一盒子内采用
        // 贴纸自身比例，使图片填满它且比例不变；文字卡片保持它被排布时的槽位。
        readonly property real ghostAspect: page.dragIsText ? 1.0
            : Math.max(0.25, Math.min(4.0, page.dragAspect))
        readonly property real slotWidth: Math.max(24, page.dragCardWidth)
        readonly property real slotHeight: Math.max(24, page.dragCardHeight)
        // Fit the sticker's aspect INSIDE the card slot, never stretch it: a wide
        // bitmap becomes a short floating card, a tall one becomes narrow.
        // 在卡片槽位"内"适配贴纸比例，绝不拉伸：宽图变成矮的悬浮卡，高图变成窄的。
        readonly property real fittedWidth: slotWidth / slotHeight > ghostAspect
            ? slotHeight * ghostAspect : slotWidth
        readonly property real fittedHeight: slotWidth / slotHeight > ghostAspect
            ? slotHeight : slotWidth / ghostAspect
        width: page.dragIsText ? slotWidth : fittedWidth
        height: page.dragIsText ? slotHeight : fittedHeight
        // Centred on the cursor, exactly like the card the user grabbed.
        // 以光标为中心，与用户抓起的那张卡片一致。
        x: page.dragScenePoint.x - width / 2
        y: page.dragScenePoint.y - height / 2
        // 88%: it has to read as "in flight" rather than as a second, solid card.
        // 88%：它应读作"正在拖动"，而不是第二张实心卡片。
        opacity: 0.88

        Rectangle {
            anchors.fill: parent
            radius: theme.radius
            color: theme.surfaceAlt
            border.color: theme.accent
            border.width: 2
        }

        // A still frame is the instant placeholder; for an animated GIF the
        // `AnimatedImage` is layered ON TOP of it and keeps playing while the card
        // is in flight. Both use PreserveAspectFit, so the floating card keeps the
        // sticker's original proportions instead of stretching it to the slot.
        // 静态帧是即时占位；动画 GIF 的 `AnimatedImage` 叠在它"上面"，并在拖拽期间持续
        // 播放。两者都用 PreserveAspectFit，悬浮卡片保持贴纸原始比例，而不是被拉伸到槽位
        // 尺寸。
        Image {
            anchors.fill: parent
            anchors.margins: 4
            // The still preview stays visible UNDER the animated layer. It is
            // already decoded for the card (the provider serves it), so it
            // appears immediately and prevents the "blank white card" flash
            // while `AnimatedImage` opens the GIF.
            // 静态预览始终显示在动画层"下面"。它已为卡片解码（由提供器提供），因此立即
            // 出现，避免 `AnimatedImage` 打开 GIF 期间闪出"空白白卡"。
            visible: !page.dragIsText
            source: page.dragPreviewUrl !== ""
                    ? page.dragPreviewUrl : page.dragMediaUrl
            fillMode: Image.PreserveAspectFit
            cache: false
            smooth: true
            asynchronous: true
        }

        AnimatedImage {
            objectName: "dragAnimatedImage"
            anchors.fill: parent
            anchors.margins: 4
            visible: !page.dragIsText && page.dragAnimated
            source: page.dragMediaUrl
            playing: visible
            fillMode: Image.PreserveAspectFit
            cache: false
            smooth: true
        }

        Text {
            objectName: "dragGhostText"
            anchors.fill: parent
            anchors.margins: 10
            visible: page.dragIsText
            text: page.dragText
            wrapMode: Text.Wrap
            maximumLineCount: 8
            elide: Text.ElideRight
            color: theme.text
            font.family: theme.fontFamily
            font.pixelSize: 12
        }
    }

    // ---- insertion guide -------------------------------------------------
    //
    // A single accent bar with a soft halo, drawn at page level for both the grid
    // and the masonry. See `insertGuideVisible` for why this is not inside the
    // delegate.
    // 页面级的单条强调色引导条（带柔和光晕），网格与瀑布流共用。为什么不放在委托里，见
    // `insertGuideVisible` 的说明。
    Item {
        id: insertGuide
        objectName: "insertGuide"
        visible: page.insertGuideVisible
        z: 890

        readonly property real inset: Math.max(2, page.cardGap / 2)
        // A thin line, not a glowing capsule: the guide should read as part of
        // the theme, like a caret, rather than as a second control.
        // 细线而不是发光胶囊：引导条应与主题融为一体，像文本光标一样，而不是第二个控件。
        readonly property real thickness: 2
        readonly property real lineX: page.dropAfter
            ? page.guideLeft + page.guideWidth - inset - thickness
            : page.guideLeft + inset
        readonly property real lineY: page.dropAfter
            ? page.guideTop + page.guideHeight - inset - thickness
            : page.guideTop + inset
        readonly property real lineLength: page.dropVertical
            ? Math.max(8, page.guideWidth - page.cardGap)
            : Math.max(8, page.guideHeight - page.cardGap)

        x: page.dropVertical ? page.guideLeft + inset : lineX
        y: page.dropVertical ? lineY : page.guideTop + inset
        width: page.dropVertical ? lineLength : thickness
        height: page.dropVertical ? thickness : lineLength
        opacity: 1.0

        // One solid line, foreground-coloured so it is white on the dark theme
        // and dark on the light one. No halo, no shader, no translucent layer.
        // 一条实线，用前景色：深色主题下为白、浅色主题下为深色。没有光晕、没有着色器、
        // 没有半透明层。
        Rectangle {
            anchors.fill: parent
            color: theme.uiColors.foreground
        }
    }

    // ---- menus and dialogs -------------------------------------------------

    UiMenu {
        // Item 型弹窗：在场景内绘制。无边框工具窗口上 Window 型原生弹窗不显示。
        // Item-type popup: rendered inside the scene, because a Window-type
        // native popup does not show on a frameless tool window.
        popupType: Popup.Item
        id: groupTabMenu
        property int targetId: -1
        property bool targetBuiltin: false

        function openFor(groupId, builtin) {
            groupTabMenu.targetId = groupId
            groupTabMenu.targetBuiltin = builtin
            popup()
        }

        UiMenuItem {
            text: page.app ? page.app.trE("rename", page.app.languageEpoch) : ""
            onTriggered: groupDialog.openRename(groupTabMenu.targetId)
        }
        UiMenuSeparator {}
        UiMenuItem {
            text: page.app ? page.app.trE("delete", page.app.languageEpoch) : ""
            enabled: !groupTabMenu.targetBuiltin
            onTriggered: groupDialog.openDelete(groupTabMenu.targetId)
        }


        // 自定义 background 会把菜单宽度折叠为 0（Qt 6.11 Basic 实测），因此用
        // 调色板着色默认背景。
        // A custom background collapses the menu width to 0 (measured on Qt
        // 6.11 Basic), so the default background is themed via the palette.
    }

    // The arrange menu, raised by a right-click on BLANK space in the grid - the original project's
    // gesture, restored.
    //
    // # Why it moved back here
    //
    // These entries used to live on the GROUP TAB menu, moved there because "a full grid has
    // no blank
    // space". That reasoning described one library, not the gesture: the arrange/ sort actions
    // are about
    // the CARDS ON SCREEN, and the blank space under the last row is where a user's hand
    // reaches for them.
    // Putting them on a tab's menu also made them act on a group that is not the one being
    // looked at,
    // which is why that version had to disable them for every other tab.
    //
    // They now apply to the CURRENT group, and the group tab menu keeps the operations that
    // really are
    // about a group (rename, delete).
    // 整理菜单，由网格"空白处"右键唤起——恢复原项目的手势。
    //
    // # 为什么搬回这里
    //
    // 这些条目过去住在"分组标签"的菜单里，理由是"铺满卡片的网格没有空白处"。那句话描述的只是一个素材库，
    // 而不是这个手势：整理与排序针对的是"屏幕上的卡片"，而最后一行之下的空白处正是手会伸向它们的地方。
    // 把它们放在标签菜单里还使它们作用于一个并非正在查看的分组，所以那一版不得不对其他每个标签禁用它们。
    //
    // 现在它们作用于"当前"分组，而分组标签菜单保留真正与分组有关的操作（重命名、删除）。
    UiMenu {
        // Item 型弹窗：在场景内绘制（无边框工具窗口上原生弹窗不显示）。
        // Item-type popup: rendered inside the scene (a native popup does not show on a
        // frameless window).
        popupType: Popup.Item
        id: blankMenu
        objectName: "blankMenu"

        function openAt(sceneX, sceneY) {
            // Scene coordinates to the popup's parent (the page), for the same reason as
            // `cardMenu.openFor`.
            // 把场景坐标换算到弹出层的父元素（页面），理由同 `cardMenu.openFor`。
            var scene = page.Window.window ? page.Window.window.contentItem : null
            if (!scene) {
                popup(sceneX, sceneY)
                return
            }
            var local = page.mapFromItem(scene, sceneX, sceneY)
            popup(local.x, local.y)
        }

        UiMenuItem {
            text: page.app ? page.app.trE("rearrange",
                                          page.app.languageEpoch) : ""
            enabled: page.app && page.app.groups.currentId >= 0
            onTriggered: page.app.rearrangeGroup(page.gridColumnCount())
        }
        UiMenuSeparator {}
        UiMenuItem {
            text: page.app ? page.app.trE("sort_by_name",
                                          page.app.languageEpoch) : ""
            enabled: page.app && page.app.groups.currentId >= 0
            onTriggered: page.app.sortGroup("name", false)
        }
        UiMenuItem {
            text: page.app ? page.app.trE("sort_by_time",
                                          page.app.languageEpoch) : ""
            enabled: page.app && page.app.groups.currentId >= 0
            onTriggered: page.app.sortGroup("time", false)
        }
        UiMenuItem {
            text: page.app ? page.app.trE("sort_by_freq",
                                          page.app.languageEpoch) : ""
            enabled: page.app && page.app.groups.currentId >= 0
            onTriggered: page.app.sortGroup("freq", true)
        }
        // A custom `background` collapses a menu's width to 0 on Qt 6.11 Basic (measured), so
        // the default
        // background is themed through the palette like the other menus here.
        // 自定义 `background` 会让菜单宽度在 Qt 6.11 Basic 上塌成 0（实测），因此与这里的其他菜单一样，
        // 通过调色板着色默认背景。
    }

    // The card menu, the original's: edit-mode entry, send, rename/text-edit,
    // move-to-group, delete.
    // 卡片菜单，即原版菜单：编辑模式入口、发送、重命名/编辑文字、移动到分组、删除。
    UiMenu {
        // Item 型弹窗：在场景内绘制。无边框工具窗口上 Window 型原生弹窗不显示。
        // Item-type popup: rendered inside the scene, because a Window-type
        // native popup does not show on a frameless tool window.
        popupType: Popup.Item
        id: cardMenu
        objectName: "cardMenu"
        property int targetId: -1

        // The move targets and their count, held HERE rather than read from the submenu's
        // Repeater.
        //
        // # Why the Repeater's own `count` cannot be used
        //
        // A `Menu` does not instantiate a submenu's contents until that submenu is open —
        // that is how QML keeps a deep menu cheap. So a `Repeater` living inside the
        // submenu reports `count === 0` for as long as the submenu is closed, and a parent
        // item whose `enabled` reads that count is therefore ALWAYS disabled. It cannot be
        // clicked, so the submenu never opens, so the count never becomes non-zero: the
        // item is greyed out permanently and "移动到分组" was unreachable from the card
        // menu.
        //
        // Measuring the target list here breaks the circularity: Python provides the list
        // when the menu opens, and both the parent's `enabled` and the submenu's contents
        // read that one value.
        //
        // 移动目标及其数量放在"此处"，而不是从子菜单 Repeater 读取。
        //
        // # 为什么不能用 Repeater 自身的 `count`
        //
        // `Menu` 在子菜单打开之前不会实例化其内容——这正是 QML 让深层菜单保持廉价的方式。因此
        // 位于子菜单内的 `Repeater` 在子菜单关闭期间一直报告 `count === 0`，而 `enabled` 读取该
        // 计数的父项因此"永远"是禁用的。它无法被点击，于是子菜单永不打开，于是计数永不非零：该项
        // 被永久置灰，而"移动到分组"从卡片菜单无法到达。
        //
        // 在此测量目标列表打破了这一循环：Python 在菜单打开时提供列表，父项的 `enabled` 与子菜单
        // 的内容读同一个取值。
        property var moveTargets: []
        // Whether the target is a text sticker: drives the "edit text" vs
        // "rename" label. Cached at open time so the label needs no Python call.
        // 目标是文字贴纸吗：决定"编辑文字"还是"重命名"标签。打开时缓存，使标签无需
        // Python 调用。
        property bool editingText: false

        function openFor(id, gx, gy) {
            targetId = id
            var row = page.app.sticker(id)
            editingText = !!(row && row.text_content)
            // The move targets are built HERE, at open time. Two reasons, both load-bearing:
            //
            //   * the list is what enables the submenu's parent item, and that item's state
            //     is read while the parent menu is open;
            //   * `groupsForSticker` is a Python call, and a `Menu`'s `aboutToShow` is not a
            //     reliable place for one.
            // 移动目标在"打开时"在此构建。两个原因都是承重的：
            //
            //   * 该列表正是启用子菜单父项的东西，而父项的状态在父菜单打开期间被读取；
            //   * `groupsForSticker` 是一次 Python 调用，而 `Menu` 的 `aboutToShow` 不是
            //     执行它的可靠位置。
            var targets = page.app.groupsForSticker(id)
            moveTargets = targets
            // `(gx, gy)` arrive in WINDOW CONTENT coordinates - the cards map through the
            // window, and the
            // sweep hit test consumes the same frame. `popup(x, y)` positions against this
            // menu's PARENT,
            // which is the library page, and the page starts BELOW the toolbar (46 px), so
            // passing content
            // coordinates straight through dropped the menu by exactly the toolbar's height.
            // That is the
            // reported "the menu appears beside the card instead of beside the mouse".
            // `(gx, gy)` 是"窗口内容"坐标——卡片经窗口映射，扫选命中测试消费的也是同一坐标系。而
            // `popup(x, y)` 是相对本菜单"父元素"定位的，也就是表情库页，而该页从工具栏下方（46px）开始，
            // 因此直接透传内容坐标会让菜单恰好下移一个工具栏的高度。这正是被报告的"菜单出现在卡片旁边而不是
            // 鼠标旁边"。
            var scene = page.Window.window ? page.Window.window.contentItem : null
            if (scene) {
                var local = page.mapFromItem(scene, gx, gy)
                popup(local.x, local.y)
            } else {
                popup(gx, gy)
            }
        }

        UiMenuItem {
            text: page.app.trE("edit_mode", page.app.languageEpoch)
            enabled: !page.editMode
            onTriggered: page.editMode = true
        }
        UiMenuSeparator {}
        UiMenuItem {
            text: page.app.trE("send_copy", page.app.languageEpoch)
            onTriggered: page.app.sendSticker(cardMenu.targetId)
        }
        UiMenuSeparator {}
        UiMenuItem {
            // A text sticker edits its content; an image sticker renames — the
            // same branch the original menu took.
            // 文字贴纸编辑内容；图片贴纸重命名——与原版菜单同一分支。
            //
            // The label goes through `trE` with the language epoch like every other
            // entry, or it kept the old language after a switch; and the branch is
            // cached by `openFor` instead of calling Python again here.
            // 标签与其余条目一样经带语言纪元的 `trE`，否则切换语言后它仍显示旧语言；分支由
            // `openFor` 缓存，而不是在此再调一次 Python。
            text: page.app ? page.app.trE(cardMenu.editingText ? "edit_text" : "rename",
                                          page.app.languageEpoch) : ""
            onTriggered: editDialog.openFor(cardMenu.targetId)
        }
        // One item that opens the move dialog, instead of a cascade or a flat list.
        //
        // The history here is worth keeping: this was a `Menu` submenu fed by a `Repeater`
        // (which cannot add entries to a `Menu` at all), then by an `Instantiator` (which can,
        // but inserting into an already-open menu does not resize it, so the entries could
        // exist invisibly), and then a flat list of entries in this same menu. The user's
        // report for the flat version was the clearest of all: "什么显示都没有，没有二级菜单
        // 也没有反应" — no submenu, no reaction, and not even a hover highlight.
        //
        // So it does not go through the menu's content pipeline at all now. A dialog with a
        // `ListView` is the most ordinary QML there is, it is built once when it opens, and a
        // short list in a dialog is easier to read and click than any cascade.
        //
        // 一个打开移动对话框的条目，取代级联或扁平列表。
        //
        // 这里的历史值得保留：它曾是 `Menu` 子菜单，由 `Repeater` 提供内容（那根本无法向 `Menu`
        // 添加条目），后来改由 `Instantiator`（可以，但向已打开的菜单插入不会让它重新调整尺寸，
        // 因此条目可能存在却不可见），再后来是本菜单里的扁平条目列表。用户对扁平版本的反馈最为明确：
        // "什么显示都没有，没有二级菜单也没有反应"——没有子菜单、没有反应，连悬停高亮都没有。
        //
        // 因此它现在完全不走菜单的内容管线。带 `ListView` 的对话框是最普通的 QML，在打开时构建一次，
        // 而对话框里的短列表比任何级联都更容易阅读和点击。
        UiMenuItem {
            text: page.app.trE("move_to_group", page.app.languageEpoch)
            // Read the list `openFor` already computed instead of calling Python a
            // second time for the same answer (`moveTargets` was write-only before).
            // 读取 `openFor` 已经算好的列表，而不是为同一个答案再调一次 Python
            // （`moveTargets` 此前是只写属性）。
            enabled: cardMenu.moveTargets.length > 0
            onTriggered: moveDialog.openFor(cardMenu.targetId)
        }
        UiMenuSeparator {}
        UiMenuItem {
            text: page.app.trE("delete", page.app.languageEpoch)
            onTriggered: page.openDelete(cardMenu.targetId)
        }

        // 自定义 background 会把菜单宽度折叠为 0（Qt 6.11 Basic 实测），因此用
        // 调色板着色默认背景。
        // A custom background collapses the menu width to 0 (measured on Qt
        // 6.11 Basic), so the default background is themed via the palette.
    }

    // Delete confirmation, scoped to the view.
    //
    // In a concrete group the card is one row and a simple confirm is the whole
    // decision. In the All view the card folds every copy of the picture, so when
    // there is more than one copy the user is sent to `DeleteCopiesDialog` to pick
    // which ones go - the original project's behaviour, and the only way to keep a
    // picture in one group and delete it from another.
    // 删除确认，范围限定在当前视图。
    //
    // 在具体分组里卡片就是一行，一次简单确认就是全部决定。在"全部"视图里卡片折叠了这张图的
    // 每一份副本，因此当副本多于一份时，用户会被送到 `DeleteCopiesDialog` 去挑要删哪些——
    // 这是原项目的行为，也是"在一个分组保留、从另一个分组删除"的唯一方式。
    function openDelete(id) {
        var copies = page.app ? page.app.copiesForSticker(id) : []
        if (page.app && page.app.currentGroupId() < 0 && copies.length > 1) {
            copiesDialog.openFor(id)
            return
        }
        deleteDialog.openFor(id)
    }

    Dialog {
        // Item 型弹窗：在场景内绘制。无边框工具窗口上 Window 型原生弹窗不显示。
        // Item-type popup: rendered inside the scene, because a Window-type
        // native popup does not show on a frameless tool window.
        popupType: Popup.Item
        id: deleteDialog
        anchors.centerIn: parent
        modal: true
        standardButtons: Dialog.Yes | Dialog.Cancel
        title: page.app.trE("confirm_delete", page.app.languageEpoch)
        width: Math.min(380, page.width - 40)

        property int targetId: -1
        property string stickerName: ""

        function openFor(id) {
            deleteDialog.targetId = id
            var row = page.app ? page.app.sticker(id) : null
            deleteDialog.stickerName = row
                                        ? String(row.original_name
                                                 || row.text_content || "")
                                        : ""
            open()
        }

        contentItem: Label {
            text: page.app
                  ? page.app.trArgsE("confirm_delete_msg",
                                     JSON.stringify({name: deleteDialog.stickerName}),
                                     page.app.languageEpoch)
                  : ""
            wrapMode: Text.WordWrap
            color: theme.text
            font.pixelSize: theme.fontSizeBody
        }

        background: Rectangle {
            color: theme.surface
            radius: theme.radiusLarge
            border.color: theme.border
        }

        onAccepted: page.app.deleteSticker(deleteDialog.targetId)
    }

    // Which copies of one picture to delete (All view, more than one copy).
    DeleteCopiesDialog {
        id: copiesDialog
        app: page.app
    }

    // The move-to-group picker. A dialog rather than a menu cascade — see MoveDialog.qml for
    // the three separate ways the menu approach failed.
    // 移动分组的选取器。用对话框而不是菜单级联——菜单做法的三种各自独立的失败方式见
    // MoveDialog.qml。
    MoveDialog {
        id: moveDialog
        popupType: Popup.Item
        app: page.app
    }

    // Rename (image) / edit-text (text) dialog — one dialog for both, like the
    // original's pair of dialogs collapsed by the shared backend operation.
    // 重命名（图片）/编辑文字（文字）对话框——两者共用一个对话框，如同原项目的一对
    // 对话框被共享的后端操作合并。
    Dialog {
        // Item 型弹窗：在场景内绘制。无边框工具窗口上 Window 型原生弹窗不显示。
        // Item-type popup: rendered inside the scene, because a Window-type
        // native popup does not show on a frameless tool window.
        popupType: Popup.Item
        id: editDialog
        anchors.centerIn: parent
        modal: true
        standardButtons: Dialog.Ok | Dialog.Cancel
        width: Math.min(380, page.width - 40)

        property int targetId: -1
        property string targetName: ""
        property bool editingText: false
        // A BINDING (not assigned in `openFor`), so the language epoch can re-evaluate it
        // while the dialog is open; `editingText` drives which key is used.
        // 一条"绑定"（不在 `openFor` 里赋值），使语言纪元能在对话框打开期间重新求值；
        // `editingText` 决定用哪个键。
        title: page.app
               ? page.app.trE(editDialog.editingText ? "edit_text_dialog" : "rename",
                              page.app.languageEpoch)
               : ""

        function openFor(id) {
            var row = page.app.sticker(id)
            targetId = id
            editingText = row.isText === true || (row.text_content || "") !== ""
            targetName = row.original_name || ""
            nameField.text = editingText ? (row.text_content || "") : targetName
            textField.text = editingText ? (row.text_content || "") : ""
            open()
            if (editingText) {
                textField.forceActiveFocus()
            } else {
                nameField.forceActiveFocus()
                nameField.selectAll()
            }
        }

        onAccepted: {
            if (editingText) {
                page.app.setStickerText(targetId, textField.text)
            } else {
                page.app.renameSticker(targetId, nameField.text)
            }
        }

        contentItem: ColumnLayout {
            spacing: theme.spacing

            Label {
                Layout.fillWidth: true
                // `trE` with the epoch, not `tr`: this is a BINDING, so without the epoch
                // it kept the language it was first evaluated in while the dialog stayed
                // alive (dialogs are created once at startup and never rebuilt).
                // 用带纪元的 `trE` 而不是 `tr`：这是一条"绑定"，没有纪元时它会一直保留首次求值
                // 时的语言，而对话框只在启动时创建一次、从不重建。
                text: page.app ? page.app.trE(
                                     editDialog.editingText ? "edit_text_prompt"
                                                            : "new_name",
                                     page.app.languageEpoch) : ""
                color: theme.textMuted
                font.pixelSize: theme.fontSizeSmall
                wrapMode: Text.WordWrap
            }

            UiTextField {
                id: nameField
                Layout.fillWidth: true
                visible: !editDialog.editingText
                selectByMouse: true
                // NO `background` override: it drew a `theme.surfaceAlt` rectangle with a
                // `theme.accent` focus border, which replaced `UiTextField`'s shell and put
                // the legacy
                // BLUE back on a field the design system had already restyled. Same defect as
                // the one
                // in `GroupDialog`, which is why it looked fixed there and not here.
                // 不覆写 `background`：它自绘 `theme.surfaceAlt` 矩形并用 `theme.accent` 作聚焦边框，
                // 替换了 `UiTextField` 的外壳，并把旧"蓝色"重新加到一个设计系统已经重做过样式的字段上。
                // 与 `GroupDialog` 里的缺陷相同——所以那边看起来修好了，这里却没有。
                onAccepted: editDialog.accept()
            }

            // Text stickers get a MULTI-LINE editor.
            //
            // This dialog used to reuse the single-line rename field for both jobs, so
            // a sticker whose content was several lines could only be edited into one
            // line: the newline had nowhere to be typed. A text sticker is a phrase,
            // and a phrase has lines.
            // 文字贴纸得到一个"多行"编辑器。
            //
            // 本对话框过去两个用途共用单行重命名字段，于是内容为多行的贴纸只能被编辑成一行：
            // 换行符没有地方可以输入。文字贴纸是一句话，而一句话会有多行。
            TextArea {
                id: textField
                Layout.fillWidth: true
                Layout.preferredHeight: 168
                visible: editDialog.editingText
                clip: true
                wrapMode: TextArea.Wrap
                selectByMouse: true
                color: theme.text
                font.pixelSize: theme.fontSizeBody
                // Ctrl+Enter confirms, Escape cancels - the original's dialog
                // documented exactly these two keys on its hint line.
                // Ctrl+Enter 确认、Escape 取消——原项目对话框的提示行写的正是这两个键。
                Keys.onPressed: function (event) {
                    if (event.key === Qt.Key_Escape) {
                        editDialog.reject()
                        event.accepted = true
                    } else if ((event.key === Qt.Key_Return
                                || event.key === Qt.Key_Enter)
                               && (event.modifiers & Qt.ControlModifier)) {
                        editDialog.accept()
                        event.accepted = true
                    }
                }
                background: Rectangle {
                    color: theme.surfaceAlt
                    radius: theme.radius
                    border.color: textField.activeFocus ? theme.borderHover
                                                        : theme.border
                    border.width: 1
                }
            }
        }

        background: Rectangle {
            color: theme.surface
            radius: theme.radiusLarge
            border.color: theme.border
        }
    }
}
