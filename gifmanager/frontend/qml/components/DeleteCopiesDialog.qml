// Which copies of one picture should be deleted?
//
// The All view folds rows by content hash, so one card can stand for the same picture in
// several groups. Deleting the card has to mean something precise, and "everything"
// is not precise: a user who put a sticker in two groups on purpose wants to remove it
// from one of them. This dialog lists every copy and lets exactly those be checked.
//
// The original project had this dialog (a list of group checkboxes with select all /
// select none). The rewrite shipped the prompt string without the dialog, so the dialog
// said "select the groups to delete" over a Yes/Cancel box - a promise the UI could not
// keep. This restores it.
//
// 同一张图的哪些副本应当删除？
//
// "全部"视图按内容哈希折叠行，因此一张卡片可能代表同一张图存在于多个分组。删除这张卡片
// 必须有精确的含义，而"全部"并不精确：有意把一张贴纸放进两个分组的用户，只想从其中一个
// 里移除它。本对话框列出每一份副本，并只删除被勾选的那些。
//
// 原项目有这个对话框（分组复选框列表 + 全选/全不选）。重写版只搬来了提示文案而没有对话框，
// 于是它在一句"请勾选要删除的分组"下面放了一个"是/取消"框——界面无法兑现的承诺。这里补回。

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "./ui"

UiDialog {
    id: dialog

    required property var app

    // The sticker the dialog was opened for. Kept for the prompt's count and for a
    // possible re-read after the library changes underneath.
    // 打开本对话框所针对的贴纸。保留它是为了提示里的数量，以及在素材库于下方变化后重新读取。
    property int targetId: -1

    // One entry per stored copy: `{ id, groupId, groupName, name, checked }`.
    //
    // A plain array with the `checked` flag INSIDE each entry, rather than a separate
    // map, so "select all" is a rebuild of this one model: a JS object mutated in place
    // would not notify any binding, and a QML binding on `checked` is broken by the
    // control's own write the moment the user clicks it.
    // 每份存储副本一条：`{ id, groupId, groupName, name, checked }`。
    //
    // 用普通数组并把 `checked` 放在条目"内部"，而不是另用一个映射表，使"全选"只需重建
    // 这一个模型：就地修改的 JS 对象不会通知任何绑定，而 `checked` 上的 QML 绑定会被控件
    // 自身在用户点击时的写入打断。
    property var rows: []

    title: app ? app.trE("delete_copies_title", app.languageEpoch) : ""
    width: Math.min(420, parent ? parent.width - 40 : 380)
    height: {
        var wanted = 170 + rows.length * 32
        var available = parent ? parent.height - 40 : 480
        return Math.max(260, Math.min(480, Math.min(wanted, available)))
    }

    function openFor(stickerId) {
        dialog.targetId = stickerId
        var copies = app ? app.copiesForSticker(stickerId) : []
        var built = []
        for (var i = 0; i < copies.length; i++) {
            var copy = copies[i]
            // All copies start checked: the user reached this dialog through "Delete",
            // so the default is the destructive action they asked for. Unchecking is
            // how they keep a copy.
            // 所有副本默认勾选：用户是通过"删除"来到这里的，因此默认就是他们要求的那个
            // 破坏性动作。取消勾选才是"保留某一份"的方式。
            built.push({
                "id": copy.id,
                "groupId": copy.groupId,
                "groupName": copy.groupName,
                "name": copy.name,
                "checked": true
            })
        }
        dialog.rows = built
        if (built.length === 0)
            return
        dialog.open()
    }

    function checkedCount() {
        var total = 0
        for (var i = 0; i < rows.length; i++) {
            if (rows[i].checked)
                total++
        }
        return total
    }

    function setAll(value) {
        var built = []
        for (var i = 0; i < rows.length; i++) {
            var row = rows[i]
            built.push({
                "id": row.id,
                "groupId": row.groupId,
                "groupName": row.groupName,
                "name": row.name,
                "checked": value
            })
        }
        dialog.rows = built
    }

    // Flip one row by rebuilding the array. Called through `Qt.callLater`, because
    // replacing the model destroys the delegate that is currently emitting the click -
    // doing that synchronously inside its own handler is the classic QML crash shape.
    // 重建数组以翻转一行。经 `Qt.callLater` 调用，因为替换模型会销毁正在发出点击的委托——
    // 在它自己的处理器里同步这样做正是经典的 QML 崩溃形态。
    function toggle(index) {
        if (index < 0 || index >= rows.length)
            return
        var built = []
        for (var i = 0; i < rows.length; i++) {
            var row = rows[i]
            built.push({
                "id": row.id,
                "groupId": row.groupId,
                "groupName": row.groupName,
                "name": row.name,
                "checked": i === index ? !row.checked : row.checked
            })
        }
        dialog.rows = built
    }

    function chosenIds() {
        var ids = []
        for (var i = 0; i < rows.length; i++) {
            if (rows[i].checked)
                ids.push(rows[i].id)
        }
        return ids
    }

    contentItem: ColumnLayout {
        spacing: 10

        Label {
            Layout.fillWidth: true
            text: dialog.app
                  ? dialog.app.trArgsE("delete_copies_prompt",
                                       JSON.stringify({count: dialog.rows.length}),
                                       dialog.app.languageEpoch)
                  : ""
            color: theme.textMuted
            font.pixelSize: theme.fontSizeSmall
            wrapMode: Text.WordWrap
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            UiButton {
                size: "sm"
                variant: "outline"
                text: dialog.app ? dialog.app.trE("select_all_btn",
                                                  dialog.app.languageEpoch) : ""
                onClicked: dialog.setAll(true)
            }
            UiButton {
                size: "sm"
                variant: "outline"
                text: dialog.app ? dialog.app.trE("select_none_btn",
                                                  dialog.app.languageEpoch) : ""
                onClicked: dialog.setAll(false)
            }
            Item { Layout.fillWidth: true }
        }

        ListView {
            id: copyList
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            model: dialog.rows
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: UiScrollBar {
                policy: copyList.contentHeight > copyList.height
                        ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
            }

            delegate: ItemDelegate {
                id: copyRow
                required property var modelData
                required property int index

                width: copyList.width
                // 32 px rows: the checkbox's own implicit height plus two of breathing
                // room, so a long group name still reads as a row rather than a wall.
                // 32 像素行高：复选框自身隐式高度再加两像素留白，使长分组名仍读作一行而不是
                // 一堵墙。
                height: 32

                contentItem: UiCheckBox {
                    text: copyRow.modelData.groupName
                          + (copyRow.modelData.name === ""
                             ? "" : "（" + copyRow.modelData.name + "）")
                    checked: copyRow.modelData.checked === true
                    onClicked: Qt.callLater(dialog.toggle, copyRow.index)
                }

                background: Rectangle {
                    radius: theme.radius
                    color: copyRow.hovered ? theme.surfaceHover : "transparent"
                }
            }
        }
    }

    footer: Item {
        implicitHeight: footerRow.implicitHeight + 28

        RowLayout {
            id: footerRow
            anchors.fill: parent
            anchors.margins: 14
            spacing: 8

            Item { Layout.fillWidth: true }

            UiButton {
                text: dialog.app ? dialog.app.trE("cancel",
                                                  dialog.app.languageEpoch) : ""
                onClicked: dialog.close()
            }
            UiButton {
                variant: "destructive"
                enabled: dialog.checkedCount() > 0
                text: dialog.app ? dialog.app.trE("delete",
                                                  dialog.app.languageEpoch) : ""
                onClicked: {
                    if (!dialog.app)
                        return
                    dialog.app.deleteStickerCopies(dialog.chosenIds())
                    dialog.close()
                }
            }
        }
    }
}
