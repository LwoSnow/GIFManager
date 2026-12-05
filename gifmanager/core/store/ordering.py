"""Column-ordering repository: text-card containers, sorting and redistribution.

Every method here follows the same shape — read the group's rows, compute a pure
list transformation, write the result in one transaction. The arithmetic itself
lives in `gifmanager.core.grid_layout`, so the same rules can back a non-Qt
front-end.

列排序仓储：文字卡片容器、排序与重分配。

此处每个方法形状一致——读取分组行、做纯列表变换、在一个事务里写回。运算本身位于
`gifmanager.core.grid_layout`，因此同一套规则可以支撑非 Qt 前端。
"""
import logging

from gifmanager.core import grid_layout
from gifmanager.core.store import schema

log = logging.getLogger("GIFManager")

# Sort keys accepted by `sort_group_emojis` / `sort_group_emojis` 接受的排序键
SORT_NAME = "name"
SORT_TIME = "time"
SORT_FREQ = "freq"

# Window within which clicking the same sort key again flips the direction /
# 再次点击同一排序键时切换方向的窗口
SORT_TOGGLE_SECONDS = 10.0


class SortToggle:
    # Decides the direction for a sort click: clicking the same key again
    # within `SORT_TOGGLE_SECONDS` flips the direction, anything else starts
    # ascending. Kept as a tiny stateful object so the rule is testable without
    # a widget — it used to be buried inside the grid's click handler.
    # 决定一次排序点击的方向：在 `SORT_TOGGLE_SECONDS` 内再次点击同一键会切换方向，
    # 其他情况从升序开始。做成一个极小的有状态对象，使该规则无需控件即可测试——
    # 它此前埋在网格的点击处理函数里。
    def __init__(self, window_seconds=SORT_TOGGLE_SECONDS):
        self._window = float(window_seconds)
        self._last_key = None
        self._last_at = 0.0
        # Declared here as well as in `reset`, because `click` reads it whenever
        # the key matches the previous one - and a matching key with `None` as
        # the previous key raised AttributeError instead of returning a
        # direction. / 在此与 `reset` 中都声明，因为只要按键与上一次相同
        # `click` 就会读取它——而与 `None` 相同的键会抛 AttributeError 而不是返回
        # 一个方向。
        self._last_descending = False

    def click(self, sort_key, now):
        # Returns the direction to use: True for descending /
        # 返回要使用的方向：True 表示降序
        if sort_key == self._last_key and (now - self._last_at) <= self._window:
            descending = not self._last_descending
        else:
            descending = False
        self._last_key = sort_key
        self._last_at = now
        self._last_descending = descending
        return descending

    def reset(self):
        self._last_key = None
        self._last_at = 0.0
        self._last_descending = False


class OrderingRepository:
    # "All" grid ordering, text-group column containers and redistribution.
    # "全部"网格排序、文字分组列容器与重分配。

    # ---- single-card placement / 单卡放置 --------------------------------

    def set_visual_order(self, group_id, ordered_ids, columns):
        # Persist a VISUAL (row-major) order by rewriting every card's (column, position).
        #
        # # Why the visual order is the one that matters
        #
        # The store is COLUMN-major and the model transposes it to row-major for the grid
        # (`models.StickerModel._transpose_to_visual`). Editing one stored position - "insert
        # this card at
        # the target's (column, order)" - therefore does NOT put it next to the target on
        # screen: two cards
        # in one column end up in different ROWS, and the reported symptom was a reorder that landed
        # somewhere unrelated.
        #
        # Assigning round-robin columns (col = index % columns, order = index // columns)
        # transposes back to
        # exactly the requested sequence, because the transposer reads level by level and,
        # within a level,
        # column by column in ascending order. So one call with the whole visual order is the
        # only way to
        # make "the card goes here" true on screen.
        # 以"视觉"（行主序）顺序持久化：重写每张卡片的（列, 位置）。
        #
        # # 为什么视觉顺序才是要紧的那个
        #
        # 存储是"列主序"，而模型为网格转置成行主序（`models.StickerModel._transpose_to_visual`）。因此只改
        # 一个存储位置——"把这张卡插到目标的（列, 位置）"——并不能让它在屏幕上落在目标旁边：同一列的两张卡片
        # 会出现在不同的行，被报告的症状正是"重排后落到了无关的位置"。
        #
        # 按"轮转"分配列（col = index % columns，order = index // columns）转置回来恰好就是请求的顺序，因为
        # 转置器逐层读取、层内按列升序。因此用完整视觉顺序调用一次，才是让"卡片放到这里"在屏幕上成立的唯一
        # 办法。
        columns = max(1, int(columns or 1))
        ids = [int(emoji_id) for emoji_id in (ordered_ids or [])]
        if not ids:
            return False
        for index, emoji_id in enumerate(ids):
            self._conn.execute(
                "UPDATE emojis SET col_index=?, sort_order=?, user_sorted=1"
                " WHERE id=? AND group_id=?",
                (index % columns, index // columns, emoji_id, int(group_id)))
        self._commit()
        return True

    def _column_ids(self, group_id, column):
        # A column's real order: the same `ORDER BY sort_order, id` the model query uses.
        # 列的"真实"顺序：与模型查询相同的 `ORDER BY sort_order, id`。
        rows = self._conn.execute(
            "SELECT id FROM emojis WHERE group_id=? AND col_index=?"
            " ORDER BY sort_order, id",
            (group_id, column)).fetchall()
        return [row[0] for row in rows]

    def _compact_column(self, group_id, column):
        # Rewrite a column's `sort_order` as 0,1,2,... in its real order.
        #
        # This is the fix for two symptoms that looked unrelated. A freshly imported library has
        # `sort_order = 0` on EVERY row (the packer assigns columns, not positions), so:
        # * two cards share the same stored (col, order) pair, and exchanging the pair - which
        # is how
        #     `swap_emoji_columns` works - changed nothing at all;
        # * reading a target's `sort_order` as its position always produced 0, so "insert
        # after" always
        #     landed at position 1.
        # Normalising before a move makes both operations act on positions the user can
        # actually see.
        # 把一列的 `sort_order` 按真实顺序重写为 0,1,2,…。
        #
        # 这是两个看似无关症状的共同修复。刚导入的素材库里"每一行"的 `sort_order` 都是 0（摊列器只分配列，
        # 不分配位置），因此：
        #   * 两张卡片共享同一对 (col, order)，而交换这对值正是 `swap_emoji_columns` 的做法——所以什么也
        #     没变；
        #   * 把目标的 `sort_order` 当位置读永远是 0，于是"插到其后"总是落在位置 1。
        # 在移动之前规范化，使两个操作都作用于用户真正看得见的位置。
        ids = self._column_ids(group_id, column)
        for index, emoji_id in enumerate(ids):
            self._conn.execute(
                "UPDATE emojis SET sort_order=? WHERE id=?", (index, emoji_id))
        self._commit()
        return ids

    def set_emoji_column(self, emoji_id, target_col, target_order):
        # Move one card into a column at a row index, RENUMBERING the whole column.
        #
        # # The bug this fixes
        #
        # It used to renumber only the rows the user had already placed (`user_sorted=1`) and
        # leave every
        # other row at its old `sort_order`. The moved card was therefore inserted into a dense
        # list of
        # placed rows and then compared against unplaced ones that still held their original
        # numbers - so
        # it frequently landed exactly where it already was, and the drag did nothing at all.
        # That is the
        # reported "insert sometimes has no effect and nothing changes".
        #
        # Rewriting every row of the target column is what makes the position real: the list
        # handed to the
        # insert is the column's ACTUAL order (`ORDER BY sort_order, id`, the same order the
        # model query
        # uses), so index N there is index N on screen.
        #
        # Rows in other columns are untouched. Gaps left behind in the card's old column are
        # harmless,
        # because the query orders by `sort_order` and never expects it to be dense.
        # 把一张卡移入某列的行位置，并"重编号整列"。
        #
        # # 本修复针对的缺陷
        #
        # 它过去只重编号用户已放置的行（`user_sorted=1`），其他行保留原有的 `sort_order`。于是被移动的卡片
        # 被插入"已放置行"的稠密列表，随后又要与仍持有原编号的未放置行比较——结果它常常恰好落在自己原来的
        # 位置，拖拽什么也没做成。这就是被报告的"插入有时失效、没有任何改动"。
        #
        # 重写目标列的每一行才让位置成为事实：交给插入的列表是该列"真实"的顺序
        # （`ORDER BY sort_order, id`，与模型查询同一顺序），因此那里的索引 N 就是屏幕上的索引 N。
        #
        # 其他列不受影响。卡片原列留下的编号空隙无害，因为查询按 `sort_order` 排序、从不要求它稠密。
        row = self._conn.execute(
            "SELECT group_id FROM emojis WHERE id=?", (emoji_id,)).fetchone()
        if not row:
            return False
        group_id = row[0]
        existing = self._conn.execute(
            "SELECT id FROM emojis WHERE group_id=? AND col_index=? AND id!=? "
            "ORDER BY sort_order, id",
            (group_id, target_col, emoji_id)).fetchall()
        ids = [r[0] for r in existing]
        target_order = max(0, min(target_order, len(ids)))
        ids.insert(target_order, emoji_id)
        for index, other_id in enumerate(ids):
            self._conn.execute(
                "UPDATE emojis SET col_index=?, sort_order=?, user_sorted=1"
                " WHERE id=?",
                (target_col, index, other_id))
        self._commit()
        return True

    def set_emoji_column_beside(self, emoji_id, target_id, after):
        # Insert one card directly above/below a target in the TARGET's column.
        #
        # The target's `sort_order` is not a stable insertion index once the dragged
        # card is removed from the same column: that removal shifts every row below
        # it by one. Reading the column's real order and locating the target there
        # is the only index that keeps "below the target" true for same-column
        # drags.
        # 把一张卡插到目标所在列的紧邻上/下方。
        #
        # 一旦从同一列移除被拖卡片，目标的 `sort_order` 就不再是稳定的插入索引：
        # 它下面的每一行都会上移一格。读取该列的真实顺序并在其中定位目标，才是让
        # "目标下方"在同列拖拽中也成立的唯一索引。
        row = self._conn.execute(
            "SELECT group_id FROM emojis WHERE id=?", (emoji_id,)).fetchone()
        target = self._conn.execute(
            "SELECT group_id, col_index FROM emojis WHERE id=?", (target_id,)).fetchone()
        if not row or not target or row[0] != target[0]:
            return False
        group_id, target_col = target[0], target[1]
        ids = [item for item in self._column_ids(group_id, target_col)
               if item != emoji_id]
        if target_id not in ids:
            return False
        index = ids.index(target_id) + (1 if after else 0)
        return self.set_emoji_column(emoji_id, target_col, index)

    def swap_emoji_columns(self, emoji_a, emoji_b):
        # Swap two cards' column and position (drag onto the middle of a card).
        # Refuses cards in different groups, which would corrupt both layouts.
        # 交换两张卡片的列与列内位置（拖到卡片中间时）。拒绝跨分组的卡片，否则会破坏
        # 两边的布局。
        rows = self._conn.execute(
            "SELECT id, group_id, col_index, sort_order FROM emojis"
            " WHERE id IN (?,?)",
            (emoji_a, emoji_b)).fetchall()
        if len(rows) != 2:
            return False
        info = {r[0]: {"group": r[1], "col": r[2], "order": r[3]} for r in rows}
        if info[emoji_a]["group"] != info[emoji_b]["group"]:
            return False
        # Normalise BEFORE reading the positions again: two cards often carry the same stored
        # (col, order) pair, and exchanging equal values is a silent no-op (see `_compact_column`).
        # 在重新读取位置之前先规范化：两张卡片常常携带相同的 (col, order)，而互换相等的值是一次静默的空操作
        # （见 `_compact_column`）。
        for column in {info[emoji_a]["col"], info[emoji_b]["col"]}:
            self._compact_column(info[emoji_a]["group"], column)
        rows = self._conn.execute(
            "SELECT id, group_id, col_index, sort_order FROM emojis"
            " WHERE id IN (?,?)",
            (emoji_a, emoji_b)).fetchall()
        info = {r[0]: {"group": r[1], "col": r[2], "order": r[3]} for r in rows}
        a, b = info[emoji_a], info[emoji_b]
        self._conn.execute(
            "UPDATE emojis SET col_index=?, sort_order=?, user_sorted=1 WHERE id=?",
            (b["col"], b["order"], emoji_a))
        self._conn.execute(
            "UPDATE emojis SET col_index=?, sort_order=?, user_sorted=1 WHERE id=?",
            (a["col"], a["order"], emoji_b))
        self._commit()
        return True

    # ---- batch packing / 批量摊列 ---------------------------------------

    def assign_unassigned_columns(self, group_id, usable_w, spacing, width_of):
        # Allocate columns for the cards the user has not placed yet: open a new
        # column while the total width still fits, otherwise append to the
        # currently shortest one. Returns the number of cards allocated.
        #
        # # Why the existence probe comes first
        #
        # The caller runs this on EVERY group reload - a group switch, a
        # debounced search keystroke, a viewport resize - and in the steady state
        # every card is already placed, so the full `get_emojis_by_group` read
        # below (one query plus a dict per row) was pure waste: measured 6.0 ms per
        # reload of a 2001-row group. The probe is a single indexed scan that
        # stops at the first unplaced row, and "nothing unplaced" means
        # `pack_columns` would have returned an empty allocation anyway, so the
        # early-out is exact rather than an approximation.
        # 为用户尚未放置的卡片分配列：总宽仍能容纳时开新列，否则追加到当前最短的列。
        # 返回分配的卡片数。
        #
        # # 为什么先做存在性探测
        #
        # 调用方在"每一次"分组重载时运行它——切换分组、防抖后的搜索按键、视口尺寸变化
        # ——而稳态下每张卡都已放置，因此下面整份 `get_emojis_by_group` 读取（一次查询
        # 加逐行字典）纯属浪费：实测 2001 行分组每次重载 6.0 毫秒。探测是一次索引扫描、
        # 遇到第一张未放置行即停，而"没有任何未放置"意味着 `pack_columns` 本来也会返回
        # 空分配，因此这个提前返回是精确的，不是近似。
        probe = self._conn.execute(
            "SELECT 1 FROM emojis WHERE group_id=? AND user_sorted=0 LIMIT 1",
            (group_id,)).fetchone()
        if probe is None:
            return 0
        emojis = self.get_emojis_by_group(group_id)
        columns = grid_layout.pack_columns(emojis, usable_w, spacing, width_of)
        unassigned = [e for e in emojis if not e.get("user_sorted")]
        if not unassigned:
            return 0
        with self.transaction() as conn:
            for column_index, rows in columns.items():
                for order, emoji in enumerate(rows):
                    # Only rows whose placement actually changes are written.
                    #
                    # `pack_columns` returns the already-placed rows as well, and
                    # the old loop rewrote ALL of them: in a 5000-row group every
                    # "4 imported files" chunk issued about 5000 UPDATEs
                    # (measured 40.5 ms per chunk, roughly 10 s of pure SQL for a
                    # 1000-file import), even though only the chunk's new cards
                    # had moved. Skipping the unchanged rows produces the same
                    # final state: a placed row's (column, order) is a no-op
                    # assignment by definition.
                    # 只有位置"确实变化"的行才写回。
                    #
                    # `pack_columns` 也会返回已放置的行，而旧循环把它们全部重写：5000 行的
                    # 分组里每个"导入 4 个文件"的块都要发约 5000 条 UPDATE（实测每块
                    # 40.5 毫秒，导入 1000 文件约 10 秒纯 SQL），而真正移动的只有该块新
                    # 导入的卡片。跳过未变化的行得到相同的最终状态：对已放置行而言，
                    # （列, 位置）的赋值按定义就是空操作。
                    if (emoji.get("user_sorted")
                            and int(emoji.get("col_index", 0) or 0) == column_index
                            and int(emoji.get("sort_order", 0) or 0) == order):
                        continue
                    conn.execute(
                        "UPDATE emojis SET col_index=?, sort_order=?, user_sorted=1"
                        " WHERE id=?",
                        (column_index, order, emoji["id"]))
        return len(unassigned)

    def assign_new_text_column(self, group_id, usable_w, spacing, width_of,
                               natural_width):
        # Place one more text card in a new column when the viewport still has
        # room, otherwise fall back to the shortest existing column.
        # 视口仍有空间时，把新的文字卡片放入一个新列；否则回退到现有的最短列。
        emojis = self.get_emojis_by_group(group_id)
        columns, counts = self._column_metrics(emojis, width_of)
        widths = list(columns.values())
        total = sum(widths) + spacing * max(0, len(widths) - 1)
        new_width = min(max(natural_width, grid_layout.MIN_CARD_WIDTH), usable_w)
        if not widths or total + spacing + new_width <= usable_w:
            return max(columns) + 1 if columns else 0
        return min(counts, key=counts.get)

    @staticmethod
    def _column_metrics(emojis, width_of):
        columns = {}
        counts = {}
        for emoji in emojis:
            index = int(emoji.get("col_index", 0) or 0)
            columns[index] = max(columns.get(index, 0), width_of(emoji))
            counts[index] = counts.get(index, 0) + 1
        return columns, counts

    # ---- redistribution / 重分配 ----------------------------------------

    def rearrange_columns(self, group_id, col_count):
        # One-click tidy: redistribute every card row-first in its current
        # visual order. Returns the number of cards rewritten.
        # 一键整理：按当前视觉顺序行优先重新分列。返回重写的卡片数。
        emojis = self.get_emojis_by_group(group_id)
        if not emojis:
            return 0
        return self._redistribute(
            [e["id"] for e in emojis], group_id, col_count)

    def sort_group_emojis(self, group_id, by=SORT_NAME, desc=False):
        # Sort a group's cards and redistribute them row-first, keeping the
        # current column count so a sort is a single tidy action rather than a
        # relayout. Returns the number of cards sorted.
        # 排序分组卡片并行优先重分配，保留当前列数，使排序是一次整理而非重新布局。
        # 返回排序的卡片数。
        emojis = self.get_emojis_by_group(group_id)
        if not emojis:
            return 0
        if by == SORT_TIME:
            # created_at has second precision; tie-break by id (insert order) /
            # created_at 秒级精度，同秒用 id（插入顺序）区分
            emojis.sort(key=lambda e: (e.get("created_at", ""), e["id"]), reverse=desc)
        elif by == SORT_FREQ:
            # Ascending = least used first, descending = most used first /
            # 升序 = 低频在前，降序 = 高频在前
            emojis.sort(key=lambda e: e.get("use_count", 0), reverse=desc)
        else:
            # Name sort: case-insensitive, empty names last /
            # 名称排序：忽略大小写，空名排后
            emojis.sort(
                key=lambda e: (e.get("original_name", "") or "").lower(),
                reverse=desc)
        col_count = grid_layout.column_count_of(emojis)
        return self._redistribute([e["id"] for e in emojis], group_id, col_count)

    def prepend_emojis(self, group_id, new_ids):
        # Put freshly added cards at the top-left: prepend them in insertion
        # order to the global order and redistribute, so existing cards shift
        # back. Returns the number of cards redistributed.
        # 把新增卡片放到左上角：按加入顺序插到全局顺序最前并重分配，旧卡整体后移。
        # 返回重分配的卡片数。
        emojis = self.get_emojis_by_group(group_id)
        if not emojis:
            return 0
        ordered = grid_layout.visual_order(emojis)
        new_set = set(new_ids)
        old_ids = [e["id"] for e in ordered if e["id"] not in new_set]
        col_count = grid_layout.column_count_of(emojis)
        return self._redistribute(list(new_ids) + old_ids, group_id, col_count)

    def prepend_latest_imports(self, group_id, count):
        # Prepend the `count` most recently imported cards (one import batch),
        # in insertion order. / 把最近导入的 `count` 张卡片（单次导入批次）按加入
        # 顺序放到最前。
        if count <= 0:
            return 0
        emojis = self.get_emojis_by_group(group_id)
        if not emojis:
            return 0
        emojis.sort(key=lambda e: e["id"], reverse=True)  # newest first / 最新在前
        new_ids = [e["id"] for e in emojis[:count]]
        new_ids.reverse()  # insertion order: earliest first / 按加入顺序：先导入的在前
        return self.prepend_emojis(group_id, new_ids)

    def _redistribute(self, ordered_ids, group_id, col_count):
        # Row-first rewrite of the whole group in one transaction /
        # 在一个事务内行优先重写整个分组
        columns = grid_layout.row_major_columns(ordered_ids, col_count)
        with self.transaction() as conn:
            for column_index, ids in enumerate(columns):
                for order, emoji_id in enumerate(ids):
                    conn.execute(
                        "UPDATE emojis SET col_index=?, sort_order=?, user_sorted=1"
                        " WHERE id=?",
                        (column_index, order, emoji_id))
        return len(ordered_ids)

    # ---- merging / 合并 -------------------------------------------------

    def merge_columns_into(self, group_id, source_cols, target_cols):
        # Merge columns into the target columns, always into the currently
        # shortest one so the result stays balanced. Returns the number of cards
        # moved. / 把列并入目标列，且总是进入当前最短的列以保持均衡。返回移动的
        # 卡片数。
        emojis = self.get_emojis_by_group(group_id)
        columns = grid_layout.merge_columns(emojis, source_cols, target_cols)
        if columns is None:
            return 0
        # `merge_columns` already moved the cards, so count them from the
        # difference between the original and merged layouts: a card counted as
        # "moved" is one whose original column no longer exists in the result.
        # （下面的 moved 只计算一次；旧实现先算了一个立刻被覆盖的版本。）
        original = {int(e.get("col_index", 0) or 0) for e in emojis}
        remaining = set(columns.keys())
        moved = sum(1 for e in emojis
                    if int(e.get("col_index", 0) or 0) in original - remaining)
        with self.transaction() as conn:
            for column_index, rows in columns.items():
                for order, emoji in enumerate(rows):
                    conn.execute(
                        "UPDATE emojis SET col_index=?, sort_order=?, user_sorted=1"
                        " WHERE id=?",
                        (column_index, order, emoji["id"]))
        return moved

    # ---- column queries / 列查询 ----------------------------------------

    def text_max_col(self, group_id):
        row = self._conn.execute(
            "SELECT MAX(col_index) FROM emojis WHERE group_id=?", (group_id,)
        ).fetchone()
        return row[0] if row and row[0] is not None else -1

    def text_col_sizes(self, group_id):
        # Rows per column, keyed by column index. (Previously dead code; kept
        # because the merge logic and tests find it useful.)
        # 各列的行数，按列号索引。（此前是死代码；保留，因为合并逻辑与测试都用得上。）
        rows = self._conn.execute(
            "SELECT col_index, COUNT(*) FROM emojis WHERE group_id=? "
            "GROUP BY col_index", (group_id,)).fetchall()
        return {r[0]: r[1] for r in rows}

    def column_widths(self, group_id, width_of):
        # Natural width of each column, i.e. the widest card in it /
        # 各列的自然宽度，即该列最宽的卡片
        emojis = self.get_emojis_by_group(group_id)
        widths = {}
        for emoji in emojis:
            index = int(emoji.get("col_index", 0) or 0)
            widths[index] = max(widths.get(index, 0), width_of(emoji))
        return widths

    def compact_text_columns(self, group_id):
        # Renumber columns 0..N-1 so a deleted column leaves no gap /
        # 把列号重排为 0..N-1，使删除一列后不留下空洞
        rows = self._conn.execute(
            "SELECT col_index FROM emojis WHERE group_id=? "
            "GROUP BY col_index ORDER BY col_index", (group_id,)).fetchall()
        mapping = grid_layout.compact_renumber([r[0] for r in rows])
        with self.transaction() as conn:
            for old, new in mapping.items():
                if old != new:
                    conn.execute(
                        "UPDATE emojis SET col_index=? WHERE group_id=? AND"
                        " col_index=?", (new, group_id, old))
        return len(mapping)


__all__ = [
    "OrderingRepository",
    "SORT_FREQ",
    "SORT_NAME",
    "SORT_TIME",
    "SORT_TOGGLE_SECONDS",
    "SortToggle",
]
