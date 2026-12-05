"""Verify the card menu's "move to group" entry actually has somewhere to move to.

# What this checks, and why it is not a submenu check any more

This file used to count the items of a `Menu` SUBMENU. That submenu no longer exists: it was fed
by a
`Repeater` (which cannot add entries to a `Menu` at all), then by an `Instantiator` (which can,
but inserting
into an already-open menu does not resize it, so the entries could exist invisibly), and the
report for that
version was "什么显示都没有，没有二级菜单也没有反应". The card menu now opens `MoveDialog`, whose `ListView`
reads a plain array.

So the thing worth asserting changed with the design, and the old assertions became stale - they
kept failing
against code that had deliberately moved on. This version asserts the three facts that make the
entry usable:

  * the bridge returns move targets for the sticker (an empty list greys the entry out);
  * the current group is NOT among them (the store would refuse that move);
  * the dialog shows exactly those targets once it is opened.

`Repeater` 无法填充 `Menu`：它重设委托的父项而不调用 `insertItem`，因此子菜单打开时是空的。这段历史
已被放弃——卡片菜单现在打开 `MoveDialog`，其 `ListView` 读取一个普通数组。值得断言的东西随设计一起
改变了，旧断言留在了已被刻意放弃的代码上，因此一直失败。本版本断言让该条目可用的三件事：桥为贴纸返回
了目标（空列表会让条目置灰）；当前分组"不在"目标里（存储层会拒绝这种移动）；对话框打开后恰好显示这些
目标。
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHONUTF8"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    from PySide6.QtCore import QObject
    from PIL import Image

    from gifmanager.backend import MemorySettingsStore, create_backend
    from gifmanager.frontend.qml import app as qml_app
    from gifmanager.frontend.qt.bridge import BackendAdapter

    application = qml_app.build_application([])
    problems = []
    tmp = tempfile.mkdtemp(prefix="gifmanager-menu-")
    backend = create_backend(data_dir=tmp, settings_store=MemorySettingsStore(),
                             log=False)
    try:
        # Three groups so "targets" is a real set rather than a single edge case, and the
        # sticker lives in
        # the FIRST of them - so the current group must be excluded from its own target list.
        # 三个分组，使"目标"是一个真正的集合而不是单一特例；贴纸住在第一个分组里，因此当前分组必须被
        # 排除在它自己的目标列表之外。
        group_a = backend.store.create_group("A", "image")
        group_b = backend.store.create_group("B", "image")
        group_c = backend.store.create_group("C", "image")
        path = os.path.join(tmp, "x.png")
        Image.new("RGB", (32, 32), (200, 60, 60)).save(path)
        backend.store.import_emoji(group_a, path, auto_convert=False)

        adapter = BackendAdapter(backend)
        engine, bridge, theme, warnings = qml_app.create_engine(adapter, strict=True)
        bridge.selectGroup(group_a)
        application.processEvents()

        root = engine.rootObjects()[0]
        menu = None
        for child in root.findChildren(QObject):
            if child.objectName() == "cardMenu":
                menu = child
                break
        if menu is None:
            print("MENU CHECK FAILED: cardMenu not found")
            return 1

        sticker_id = bridge.stickers.data(bridge.stickers.index(0, 0),
                                          bridge.stickers.IdRole)
        menu.openFor(sticker_id, 10, 10)
        application.processEvents()

        targets = menu.property("moveTargets")
        names = [target.get("name") for target in (targets or [])]
        print("sticker group      :", group_a, "(A)")
        print("other groups       :", group_b, "(B),", group_c, "(C)")
        print("moveTargets        :", names)
        print("move item enabled  :", bool(targets))
        print()

        if not targets:
            problems.append("moveTargets is empty, so the move entry is greyed out")
        if "B" not in names:
            problems.append(f"group B is missing from the targets: {names}")
        if "A" in names:
            problems.append("the sticker's own group is offered as a target, which the store "
                            "would refuse")

        # ---- the dialog itself ------------------------------------------------
        # ---- 对话框本身 --------------------------------------------------------
        dialog = None
        for child in root.findChildren(QObject):
            if child.objectName() == "moveDialog":
                dialog = child
                break
        if dialog is None:
            problems.append("moveDialog not found, so the entry has nowhere to open")
        else:
            dialog.openFor(sticker_id)
            application.processEvents()
            dialog_targets = dialog.property("targets")
            dialog_names = [target.get("name") for target in (dialog_targets or [])]
            print("dialog targets     :", dialog_names)
            print("dialog visible     :", dialog.property("visible"))
            if dialog_names != names:
                problems.append(
                    f"the dialog lists {dialog_names!r} but the menu offered {names!r}")
            if not dialog.property("visible"):
                problems.append("the dialog did not open")
            close = getattr(dialog, "close", None)
            if callable(close):
                close()

        print()
        print("engine warnings   :", len(warnings))
        for warning in warnings:
            if "Unable" in warning or "ReferenceError" in warning:
                problems.append(f"engine warning: {warning}")

        bridge.detach()
        del engine
    finally:
        backend.close()

    print()
    if problems:
        print("MENU CHECK FAILED / 菜单检查未通过")
        for problem in problems:
            print("  " + problem)
        return 1
    print("MENU CHECK OK / 菜单检查通过")
    print("  the move entry has targets, excludes the current group, and the dialog shows the "
          "same list")
    print("  移动条目有目标、排除当前分组，且对话框显示同一份列表")
    return 0


if __name__ == "__main__":
    import os as _os

    _status = main()
    sys.stdout.flush()
    sys.stderr.flush()
    _os._exit(_status)
