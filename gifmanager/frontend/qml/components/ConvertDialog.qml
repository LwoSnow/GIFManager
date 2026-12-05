// Library-wide GIF conversion: explain, start, watch, cancel.
//
// The conversion runs in small batches between event-loop turns (see
// `conversion.py`), so this dialog can stay open, animate and cancel while it runs.
// It deliberately shows GROUP progress: a file-level total is only known after
// scanning the whole library, and scanning it upfront is the freeze the service
// exists to avoid.
//
// 全库 GIF 转换：解释、开始、观察、取消。
//
// 转换在事件循环轮次之间按小批运行（见 `conversion.py`），因此本对话框可以在转换进行时
// 保持打开、播放动画并取消。它刻意显示"分组"进度：文件级总数只有在扫描完整库后才知道，
// 而预先扫描正是本服务要避免的冻结。

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "./ui"
import "../components/ui"

UiDialog {
    // Item 型弹窗：在场景内绘制。无边框工具窗口上 Window 型原生弹窗不显示。
    // Item-type popup: rendered inside the scene, because a Window-type native
    // popup does not show on a frameless tool window.
    id: convertDialog
    objectName: "convertDialog"

    required property var app

    // Explicit guards: `a && a.b` is `undefined`, not `false`, while `app` is being
    // assigned, and `undefined` cannot be assigned to a bool property.
    // 显式防护：在 `app` 被赋值期间，`a && a.b` 是 `undefined` 而非 `false`，而
    // `undefined` 不能赋给 bool 属性。
    readonly property var converter: (convertDialog.app === undefined
                                      || convertDialog.app === null)
                                     ? null : convertDialog.app.converter
    readonly property bool hasConverter: convertDialog.converter !== null
                                         && convertDialog.converter !== undefined
    readonly property bool busy: convertDialog.hasConverter
                                 && convertDialog.converter.busy === true

    anchors.centerIn: parent
    modal: true
    width: Math.min(440, parent ? parent.width - 60 : 400)
    title: convertDialog.app
           ? convertDialog.app.trE("convert_library",
                                   convertDialog.app.languageEpoch) : ""
    // While a conversion runs, closing by accident must not stop it silently; the
    // Cancel button is the explicit way out and it reports what was done.
    // 转换进行时，误触关闭不得静默停止它；取消按钮是显式出口，它会报告已完成的部分。
    closePolicy: convertDialog.busy ? Popup.NoAutoClose : Popup.CloseOnEscape
    standardButtons: Dialog.NoButton

    contentItem: ColumnLayout {
        spacing: theme.spacing

        Label {
            Layout.fillWidth: true
            text: convertDialog.app
                  ? convertDialog.app.trE("convert_library_hint",
                                          convertDialog.app.languageEpoch) : ""
            color: theme.textMuted
            font.pixelSize: theme.fontSizeSmall
            wrapMode: Text.WordWrap
        }

        ColumnLayout {
            Layout.fillWidth: true
            spacing: theme.spacingTight
            visible: convertDialog.busy

            ProgressBar {
                Layout.fillWidth: true
                from: 0
                to: 1
                value: convertDialog.hasConverter
                       ? convertDialog.converter.fraction : 0
            }
            Label {
                Layout.fillWidth: true
                text: convertDialog.hasConverter
                      ? convertDialog.app.trArgsE(
                            "convert_progress",
                            JSON.stringify({
                                done: convertDialog.converter.groupsFinished,
                                groups: convertDialog.converter.groupCount,
                                converted: convertDialog.converter.converted,
                                failed: convertDialog.converter.failed
                            }),
                            convertDialog.app.languageEpoch)
                      : ""
                color: theme.textMuted
                font.pixelSize: theme.fontSizeSmall
                wrapMode: Text.WordWrap
            }
        }
    }

    footer: Item {
        implicitHeight: footerRow.implicitHeight + 28

        RowLayout {
            id: footerRow
            anchors.fill: parent
            anchors.margins: 14
            Layout.fillWidth: true
            spacing: 8
            Item { Layout.fillWidth: true }

            UiButton {
                visible: convertDialog.busy
                variant: "outline"
                text: convertDialog.app
                      ? convertDialog.app.trE("cancel",
                                              convertDialog.app.languageEpoch) : ""
                onClicked: if (convertDialog.hasConverter)
                               convertDialog.converter.cancel()
            }
            UiButton {
                visible: !convertDialog.busy
                text: convertDialog.app
                      ? convertDialog.app.trE("convert_start",
                                              convertDialog.app.languageEpoch) : ""
                onClicked: {
                    if (convertDialog.hasConverter)
                        convertDialog.converter.start()
                }
            }
            UiButton {
                variant: "ghost"
                text: convertDialog.app
                      ? convertDialog.app.trE("close",
                                              convertDialog.app.languageEpoch) : ""
                onClicked: convertDialog.close()
            }
        }
    }

    // Close the dialog when the run ends; the status bar carries the summary, so a
    // finished dialog would only repeat it behind a modal.
    // 运行结束时关闭对话框；摘要由状态栏承载，已完成的对话框只会在模态后面重复它。
    Connections {
        target: convertDialog.converter
        function onFinished(report) {
            convertDialog.close()
        }
    }
}
