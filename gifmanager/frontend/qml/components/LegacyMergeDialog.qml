// "An older library was found - merge it?" - asked once per legacy library, with counts.
//
// # Why a prompt instead of doing it silently
//
// The upgrade path already MERGES a 1.x library automatically when this release has never run (there is
// nothing to overwrite). That is safe because the outcome is unambiguous. The case this dialog covers is
// different: the user already has a library HERE, and a second one exists in `Documents/GIFManager` or in
// the folder a portable 1.x copy used. Silently absorbing 600 stickers into a library the user has been
// curating is not a default anyone should get, and silently ignoring them means the user never learns their
// old stickers are reachable at all.
//
// So: state what was found, how much of it, and offer to merge. The legacy folder is only READ - the merge
// copies through the normal import path (see `core/legacy_library.py`), so refusing costs nothing.
//
// # Three answers, because "no" has two meanings
//
// `稍后` leaves the question for the next start (the user may want to look at the old folder first);
// `不再提示` records a permanent refusal for THIS folder. Collapsing them into one button would decide for
// the user which of the two they meant.
//
// "发现了一个旧版素材库——要合并吗？"——每个旧库只问一次，并给出数量。
//
// # 为什么是询问而不是静默处理
//
// 当本发布"从未运行过"时（没有可覆盖的东西），升级路径已经会自动合并 1.x 素材库，那一步结果唯一、所以
// 安全。本对话框覆盖的是另一种情况：用户在这里"已经有"一个库，而在 `Documents/GIFManager` 或便携版
// 1.x 用过的目录里还存在第二个库。把 600 张贴纸静默吞进用户长期经营的库，不是任何人应得的默认；而静默
// 忽略则让用户永远不知道自己那些旧贴纸其实够得着。
//
// 因此：说清发现了什么、有多少，并提议合并。旧目录只被"读取"——合并经正常导入路径复制（见
// `core/legacy_library.py`），所以拒绝没有代价。
//
// # 三个回答，因为"不"有两种含义
//
// `稍后` 把问题留到下次启动（用户可能想先看看旧目录）；`不再提示` 记录对"这个目录"的永久拒绝。把两者
// 合并成一个按钮，等于替用户决定了他们说的是哪一种。

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components/ui"

UiDialog {
    id: dialog
    objectName: "legacyMergeDialog"

    required property var app

    // The candidate as the backend described it: `{ path, groups, stickers, texts, images }`.
    // 后端描述的候选库：`{ path, groups, stickers, texts, images }`。
    property var candidate: ({})

    title: app ? app.trE("legacy_merge_title", app.languageEpoch) : ""
    width: Math.min(460, parent ? parent.width - 40 : 420)
    height: 260

    function openFor(info) {
        dialog.candidate = info || {}
        dialog.open()
    }

    contentItem: ColumnLayout {
        spacing: 10

        Label {
            Layout.fillWidth: true
            text: {
                if (!dialog.app || !dialog.candidate || !dialog.candidate.path)
                    return ""
                return dialog.app.trArgsE(
                    "legacy_merge_body",
                    JSON.stringify({
                        "groups": dialog.candidate.groups,
                        "stickers": dialog.candidate.stickers
                    }),
                    dialog.app.languageEpoch)
            }
            wrapMode: Text.WordWrap
            color: theme.text
            font.pixelSize: theme.fontSizeBody
        }

        // The path, selectable: a user who wants to check the folder before merging needs to see it.
        // 路径，可选中：想在合并前检查该目录的用户需要看到它。
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: pathLabel.implicitHeight + 16
            color: theme.surfaceAlt
            radius: theme.radius
            border.color: theme.border
            border.width: 1

            Label {
                id: pathLabel
                anchors.fill: parent
                anchors.margins: 8
                text: dialog.candidate && dialog.candidate.path ? dialog.candidate.path : ""
                color: theme.textMuted
                font.pixelSize: theme.fontSizeSmall
                wrapMode: Text.WrapAtWordBoundaryOrAnywhere
            }
        }

        Label {
            Layout.fillWidth: true
            text: dialog.app ? dialog.app.trE("legacy_merge_note", dialog.app.languageEpoch) : ""
            wrapMode: Text.WordWrap
            color: theme.textMuted
            font.pixelSize: theme.fontSizeSmall
        }

        Item { Layout.fillHeight: true }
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
                text: dialog.app ? dialog.app.trE("legacy_merge_never",
                                                  dialog.app.languageEpoch) : ""
                onClicked: {
                    if (dialog.app && dialog.candidate)
                        dialog.app.dismissLegacyMerge(dialog.candidate.path)
                    dialog.close()
                }
            }
            UiButton {
                text: dialog.app ? dialog.app.trE("legacy_merge_later",
                                                  dialog.app.languageEpoch) : ""
                onClicked: dialog.close()
            }
            UiButton {
                variant: "default"
                text: dialog.app ? dialog.app.trE("legacy_merge_action",
                                                  dialog.app.languageEpoch) : ""
                onClicked: {
                    if (dialog.app && dialog.candidate)
                        dialog.app.mergeLegacyLibrary(dialog.candidate.path)
                    dialog.close()
                }
            }
        }
    }
}
