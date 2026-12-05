// The About page: the icon, then who made it, then the licence, then the repository.
//
// # The shape, and why it is centred rather than two columns
//
// This page used to be a two-column report: identity and licence on the left, a live
// capability table on the right. The capability table had already moved to its own settings
// category ("系统能力"), so what remained was a centred identity card trying to look like a
// document — the licence text was squeezed into a narrow column and the page had no focal
// point.
//
// It is now a single centred column in the order a person reads an about box: icon, name,
// version, author, licence, repository. The icon is the largest element, which gives the page
// the focal point it was missing.
//
// # The icon is rendered through the SVG provider
//
// `gifmanager.png` is 498 KB and fixed in size; the bundled `setting.svg` machinery already
// renders a bundled SVG at the requested size with the theme's colour injected, so the app icon
// and the GitHub mark both go through it. That keeps them crisp at any size and correct in both
// themes, and means no 498 KB bitmap has to be loaded to draw a 64 px icon.
//
// 关于页：图标、制作者、许可、仓库。
//
// # 这样的形状，以及为什么用居中而不是两列
//
// 本页过去是一份两列报告：左边是身份与许可，右边是实时能力表。能力表已经迁到它自己的设置分类
// （"系统能力"），于是剩下的是一个试图扮成文档的居中身份卡——许可文本被挤在窄列里，而页面没有视觉
// 焦点。
//
// 现在它是单一居中列，按人阅读"关于"框的顺序排列：图标、名称、版本、作者、许可、仓库。图标是最大的
// 元素，这给了页面此前缺失的焦点。
//
// # 图标经 SVG 提供器渲染
//
// `gifmanager.png` 有 498 KB 且尺寸固定；随包的 `setting.svg` 机制已经能把随包 SVG 按请求尺寸渲染、
// 并注入主题色，因此应用图标与 GitHub 标记都走它。这使它们在任意尺寸下都清晰、在两种主题下都正确，
// 也意味着不必为了画一个 64px 图标去加载 498 KB 的位图。

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components/ui"

Item {
    id: page
    required property var app

    // Card edge for the app icon. Named so the image and the label block agree on one number.
    // 应用图标的边长。命名使图像与文字块对同一个数字达成一致。
    readonly property int iconSize: 72
    readonly property int markSize: 18

    // The update service, and the state the About page shows inline. The update UI
    // used to live in a separate modal dialog opened by the tray or by this page;
    // it now lives HERE, so "check for updates" never leaves the settings window.
    // 更新服务，以及关于页内联显示的状态。更新界面过去在独立模态对话框里，由托盘或本页
    // 打开；现在它就在这里，"检查更新"不再离开设置窗口。
    readonly property var updater: (page.app === null || page.app === undefined)
                                   ? null : page.app.updater
    readonly property bool updateBusy: page.updater !== null
                                       && page.updater.busy === true
    readonly property bool updateAvailableNow: page.updater !== null
                                               && page.updater.updateAvailable === true
    readonly property bool updateDownloading: page.updater !== null
                                              && page.updater.phase === "downloading"
    readonly property bool updateStaged: page.updater !== null
                                         && page.updater.staged === true
    readonly property bool updateCanSelfInstall: page.updater !== null
                                                 && page.updater.canSelfUpdate === true
    readonly property bool updateError: page.updater !== null
                                        && page.updater.error !== ""

    function updateSizeText(bytes) {
        var value = Number(bytes) || 0
        if (value <= 0)
            return ""
        if (value < 1024 * 1024)
            return Math.round(value / 1024) + " KiB"
        return (value / (1024 * 1024)).toFixed(1) + " MiB"
    }

    function updateStatusText() {
        if (page.updater === null)
            return ""
        var u = page.updater
        var epoch = page.app.languageEpoch
        if (u.phase === "checking")
            return page.app.trE("update_checking", epoch)
        if (u.phase === "downloading")
            return page.app.trE("update_downloading_progress", epoch)
        if (u.error !== "")
            return page.app.trE("update_failed_prefix", epoch) + " " + u.error
        if (u.updateAvailable === true)
            return page.app.trArgsE(
                "update_found",
                JSON.stringify({version: u.latestVersion,
                                size: page.updateSizeText(u.size)}),
                epoch)
        if (page.updateStaged)
            return page.app.trE("update_ready", epoch)
        if (u.checked === true)
            return page.app.trE("update_latest", epoch)
        return page.app.trE("update_not_checked", epoch)
    }

    Connections {
        target: page.updater
        function onActionFailed(reason) {
            if (page.app)
                page.app.showStatus(reason, 4000)
        }
    }

    // A `Flickable` with an explicitly sized `contentHeight`, NOT a `ScrollView`.
    //
    // The first version put a `ColumnLayout` inside a `ScrollView` and positioned it with `x`
    // and `y` plus a fixed `width`. `ScrollView` derives its scrollable range from the content
    // item's IMPLICIT size, and a layout whose position is set by hand has no implicit height
    // to offer - so the scroll range was wrong and the page could not be scrolled to the bottom,
    // cutting off the repository link. The `Layout.fillHeight` spacer inside made it worse by
    // reporting a height that did not match the content.
    //
    // A `Flickable` makes the contract explicit: `contentHeight` is the column's own implicit
    // height, so the scroll range is exactly the content.
    // 用 `Flickable` 并显式指定 `contentHeight`，而不是 `ScrollView`。
    //
    // 第一个版本把 `ColumnLayout` 放进 `ScrollView`，用 `x`、`y` 加固定 `width` 定位。`ScrollView`
    // 依据内容元素的"隐式"尺寸推导可滚动范围，而位置由手工设置的布局没有隐式高度可提供——于是滚动
    // 范围是错的、页面无法滚到底部，仓库链接被截断。里面那个 `Layout.fillHeight` 弹簧使情况更糟，
    // 它报告的高度与内容并不相符。
    //
    // `Flickable` 使契约显式：`contentHeight` 就是该列自身的隐式高度，因此滚动范围恰好等于内容。
    Flickable {
        id: flick
        objectName: "aboutScroll"
        anchors.fill: parent
        clip: true
        contentWidth: width
        contentHeight: column.implicitHeight + 4 * theme.spacingLoose
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: UiScrollBar { policy: ScrollBar.AsNeeded }

        ColumnLayout {
            id: column
            // Full width, with a narrower CONTENT width applied to the wide children below.
            // Centring one narrow column inside a full-width layout is what lets a single width
            // describe both the layout and the reading measure.
            // 整宽，而"较窄的内容宽度"应用到下面那些宽子项上。在整宽布局内居中一个窄列，正是让
            // 一个宽度同时描述布局与阅读行长的做法。
            width: flick.width
            x: 0
            y: theme.spacingLoose * 2
            spacing: theme.spacing

            // The reading measure for prose and the icon block, so the licence is not a
            // 900 px line.
            // 段落文本与图标块的阅读行长，使许可不是一行 900px。
            readonly property int measure: Math.min(420, flick.width - 2 * theme.spacingLoose)

            // ---- the icon ------------------------------------------------
            Image {
                Layout.alignment: Qt.AlignHCenter
                Layout.preferredWidth: page.iconSize
                Layout.preferredHeight: page.iconSize
                // The app icon: the same `gifmanager.ico` the window and the tray use, rendered
                // from the PNG beside it at the requested size.
                // 应用图标：与窗口和托盘同一个 `gifmanager.ico`，按请求尺寸由旁边的 PNG 渲染。
                source: "image://appicon/" + theme.name
                sourceSize.width: page.iconSize
                sourceSize.height: page.iconSize
                fillMode: Image.PreserveAspectFit
                smooth: true
            }

            Label {
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: theme.spacingTight
                text: page.app ? page.app.appName : ""
                color: theme.textStrong
                font.pixelSize: theme.fontSizeHeading
                font.bold: true
            }

            Label {
                Layout.alignment: Qt.AlignHCenter
                // The version and the platform on one line: the platform is worth stating,
                // because half this application's behaviour is platform-dependent.
                // `platformLabel` (not `platformName`): the raw key is `win32` even on a
                // 64-bit Windows process, which read as a 32-bit build.
                // 版本与平台在同一行：平台值得说明，因为本应用一半的行为都与平台相关。
                // 用 `platformLabel` 而不是 `platformName`：64 位 Windows 进程的原始键同样是
                // `win32`，直接显示会被读成 32 位构建。
                text: {
                    if (!page.app)
                        return ""
                    return "v" + page.app.version
                           + (page.app.platformLabel
                              ? "   \u00b7   " + page.app.platformLabel : "")
                }
                color: theme.textMuted
                font.pixelSize: theme.fontSizeBody
            }

            // The update state, inline. `updateStatusText()` reads the updater's
            // properties, so this label follows "checking", "up to date", "new
            // version", download progress and failures without any signal handler.
            // 更新状态，内联显示。`updateStatusText()` 读取更新器的属性，因此这个标签
            // 自动跟随"检查中/最新/有新版本/下载/失败"，无需信号处理函数。
            Label {
                Layout.fillWidth: true
                Layout.maximumWidth: column.measure
                Layout.alignment: Qt.AlignHCenter
                visible: text !== ""
                text: page.updateStatusText()
                color: page.updateError ? theme.danger : theme.textMuted
                font.pixelSize: theme.fontSizeSmall
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
            }

            // Download progress. Visible only while the worker is transferring; the
            // text above already says what is happening.
            // 下载进度。仅在工作线程传输时可见；上方文字已说明正在发生什么。
            ProgressBar {
                Layout.fillWidth: true
                Layout.maximumWidth: column.measure
                Layout.alignment: Qt.AlignHCenter
                visible: page.updateDownloading
                from: 0
                to: 1
                value: page.updater ? page.updater.fraction : 0
            }

            // Why this build cannot install the update itself (source checkout,
            // Linux package manager). Stated rather than hiding the install button
            // silently.
            // 本构建为何不能自行安装更新（源码目录、Linux 包管理器）。明说而不是静默隐藏
            // 安装按钮。
            Label {
                Layout.fillWidth: true
                Layout.maximumWidth: column.measure
                Layout.alignment: Qt.AlignHCenter
                visible: page.updateAvailableNow && !page.updateCanSelfInstall
                         && page.updater !== null
                         && page.updater.selfUpdateReason !== ""
                text: page.updater ? page.updater.selfUpdateReason : ""
                color: "#D08A2C"
                font.pixelSize: theme.fontSizeSmall
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
            }

            // The two maintenance actions, SIDE BY SIDE.
            //
            // They used to be two separate centred buttons, one under the other, and because each was
            // centred on its own text width the pair read as a ragged stack (72 px above 98 px, both
            // individually centred) rather than as a row of actions. A `RowLayout` aligned centre fixes
            // both: the gap is uniform and the pair has one visual centre.
            //
            // They stay together because both are maintenance, not preferences: "check for updates" and
            // "clear all logs" are the two things a user does when something is wrong.
            // 两个维护动作"并排"。
            //
            // 它们过去是两个独立的居中按钮，一上一下，而由于各自按自己的文字宽度居中，这一对读起来是参差的
            // 堆叠（72px 在 98px 之上，各自居中），而不是一排动作。居中的 `RowLayout` 同时修好两件事：
            // 间距一致，整对只有一个视觉中心。
            //
            // 两者放在一起，是因为它们都属于维护而非偏好："检查更新"与"清除所有日志"是用户遇到问题时
            // 会做的两件事。
            RowLayout {
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: theme.spacing
                spacing: theme.spacingTight

                // A manual update check. The dialog existed with no way to reach it, so
                // the one place a user looks for "is there a newer version?" offers it.
                // 手动检查更新。对话框一直存在却没有入口，于是用户寻找"有新版本吗？"的那个地方
                // 应当提供它。
                UiButton {
                    size: "sm"
                    variant: "outline"
                    text: page.app ? page.app.trE("update_check",
                                                  page.app.languageEpoch) : ""
                    enabled: !page.updateBusy
                    onClicked: {
                        if (page.updater)
                            page.updater.check(true)
                        else if (page.app)
                            page.app.checkForUpdates()
                    }
                }

                // The update is checked and offered here; downloading and launching
                // are the same two steps the old modal dialog had, just inline.
                // 更新在此检查与提供；下载和启动仍是旧模态对话框的那两步，只是内联了。
                UiButton {
                    size: "sm"
                    variant: "primary"
                    text: page.app ? page.app.trE("update_download",
                                                  page.app.languageEpoch) : ""
                    visible: page.updateAvailableNow && !page.updateDownloading
                             && !page.updateStaged
                    enabled: page.updater !== null && !page.updateBusy
                    onClicked: {
                        var result = page.updater.download()
                        if (!result.ok && page.app)
                            page.app.showStatus(result.reason, 4000)
                    }
                }

                UiButton {
                    size: "sm"
                    variant: "primary"
                    text: page.app ? page.app.trE("update_install",
                                                  page.app.languageEpoch) : ""
                    visible: page.updateStaged && page.updateCanSelfInstall
                    enabled: page.updater !== null && !page.updateBusy
                    onClicked: {
                        var result = page.updater.install()
                        if (page.app)
                            page.app.showStatus(
                                result.ok
                                ? page.app.trE("update_install_started",
                                               page.app.languageEpoch)
                                : (result.reason || ""), 5000)
                    }
                }

                // 1.0.6 offered "clear all logs" in its settings; the QML front-end
                // dropped the entry while keeping the function. It lives next to the
                // update button because both are maintenance actions, not preferences.
                // 1.0.6 在设置里提供"清除所有日志"；QML 前端丢掉了入口却留着函数。它放在
                // 更新按钮旁边，因为两者都是维护动作而非偏好设置。
                UiButton {
                    size: "sm"
                    variant: "outline"
                    text: page.app ? page.app.trE("clear_logs",
                                                  page.app.languageEpoch) : ""
                    onClicked: if (page.app) page.app.clearLogs()
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.topMargin: theme.spacingLoose
                height: 1
                color: theme.borderStrong
            }

            // ---- the author ----------------------------------------------
            Label {
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: theme.spacingLoose
                text: page.app ? page.app.trE("made_by", page.app.languageEpoch) : ""
                color: theme.textMuted
                font.pixelSize: theme.fontSizeSmall
            }

            Label {
                Layout.alignment: Qt.AlignHCenter
                text: "LwoSnow"
                color: theme.text
                font.pixelSize: theme.fontSizeTitle
                font.bold: true
            }

            // ---- the licence ---------------------------------------------
            Label {
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: theme.spacingLoose
                text: page.app ? page.app.trE("license_group", page.app.languageEpoch) : ""
                color: theme.textMuted
                font.pixelSize: theme.fontSizeSmall
            }

            // A framed, LEFT-ALIGNED monospace block, the way a Markdown fenced code block
            // renders.
            //
            // It was a centred prose label. That is wrong for this text twice over: a licence is
            // a quotation, and a quotation reads as a block with a fixed left edge, not as
            // centred prose; and the text contains its own line structure (the copyright line,
            // then the permission paragraph), which centring destroys by giving every line a
            // different indent.
            //
            // `TextEdit` with `readOnly` and `selectByMouse` rather than a `Label`: a licence is
            // the one piece of text on this page a user may want to COPY, and a `Label` cannot
            // be selected. `textFormat: PlainText` because the string contains no markup and
            // must not be interpreted as any.
            // 一个带边框、"左对齐"的等宽块，形如 Markdown 的围栏代码块渲染出来的样子。
            //
            // 它过去是居中的段落标签。对这个文本而言这错了两次：许可是引文，而引文读起来是一个
            // 左边缘固定的块而不是居中段落；并且该文本自带行结构（版权行，然后是授权段落），居中的
            // 做法会给每一行不同的缩进，从而破坏它。
            //
            // 用 `TextEdit` 加 `readOnly`、`selectByMouse`，而不是 `Label`：许可是本页唯一用户
            // 可能想"复制"的文字，而 `Label` 无法选中。`textFormat: PlainText` 是因为该字符串
            // 不含标记，也绝不能被当作标记解释。
            Rectangle {
                Layout.fillWidth: true
                Layout.maximumWidth: column.measure
                Layout.alignment: Qt.AlignHCenter
                Layout.bottomMargin: theme.spacing
                // A fixed, readable height keeps the full MIT text visible without
                // asking a wrapped TextEdit to grow itself: `height: contentHeight`
                // on a TextEdit inside an anchored parent stayed at the layout's
                // minimum and showed only the first two lines.
                // 固定且可读的高度让完整 MIT 文本可见，而不要求自动换行的 TextEdit
                // 自增长：在锚定父项内用 `height: contentHeight` 时它停在布局最小值，
                // 只显示前两行。
                implicitHeight: 420
                color: theme.surfaceAlt
                radius: theme.radius
                border.color: theme.border
                border.width: 1

                TextEdit {

    // No context menu: see `UiTextField` for why. Only right clicks are taken, so editing and
    // selection are untouched.
    // 不显示上下文菜单：理由见 `UiTextField`。只接管右键，因此编辑与选择不受影响。
    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.RightButton
        onPressed: function (mouse) { mouse.accepted = true }
    }

                    id: licenseText
                    anchors.fill: parent
                    anchors.margins: theme.spacing
                    readOnly: true
                    selectByMouse: true
                    textFormat: TextEdit.PlainText
                    wrapMode: TextEdit.Wrap
                    text: page.app ? page.app.licenseText : ""
                    color: theme.text
                    // A monospace family, because that is what makes the block read as code
                    // rather than as body copy — and because the licence's own line breaks then
                    // line up instead of drifting.
                    // 等宽字体族，因为那正是让该块读起来像代码而不是正文的原因——也因为这样许可自身
                    // 的换行会对齐而不会漂移。
                    font.family: theme.monoFontFamily
                    font.pixelSize: theme.fontSizeSmall
                    selectionColor: theme.uiColors.selected
                    selectedTextColor: theme.uiColors.selectedForeground
                }
            }

            // ---- the repository, last, as the closing line ---------------
            //
            // NO `Layout.fillHeight` spacer here any more. It reported a height that did not
            // match the content, which is what made the enclosing `ScrollView` compute the wrong
            // scroll range - so the bottom of the page, which is exactly this link, could not be
            // reached.
            // 此处"不再"有 `Layout.fillHeight` 弹簧。它报告的高度与内容不符，正是它让外层
            // `ScrollView` 算出错误的滚动范围——于是页面底部（恰好就是这个链接）无法到达。
            Rectangle {
                Layout.fillWidth: true
                Layout.maximumWidth: column.measure
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: theme.spacingLoose
                height: 1
                color: theme.borderStrong
            }

            // A button rather than a bare label: the URL is the one thing on this page a user
            // may want to act on, and a clickable target says so.
            // 用按钮而不是裸标签：URL 是本页唯一可能让用户想"操作"的东西，而可点击的目标会表明这
            // 一点。
            UiButton {
                id: repoButton
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: theme.spacing
                Layout.bottomMargin: theme.spacingLoose
                flat: true
                onClicked: if (page.app) page.app.openUrl(page.app.repositoryUrl)

                contentItem: RowLayout {
                    spacing: theme.spacingTight

                    Image {
                        Layout.preferredWidth: page.markSize
                        Layout.preferredHeight: page.markSize
                        // `sourceSize` asks the provider for exactly this many pixels. WITHOUT it
                        // Qt renders the SVG at its intrinsic size and scales the result, and a
                        // 24-unit viewBox in an 18 px slot came out clipped rather than fitted.
                        // `sourceSize` 让提供器渲染恰好这么多像素。"没有"它时 Qt 会按 SVG 的固有
                        // 尺寸渲染再缩放结果，而 24 单位 viewBox 放进 18px 的位置会显示不全而不是被
                        // 适配。
                        source: "image://gear/github/" + theme.name
                        sourceSize.width: page.markSize
                        sourceSize.height: page.markSize
                        fillMode: Image.PreserveAspectFit
                        smooth: true
                    }

                    Label {
                        text: page.app ? page.app.repositoryUrl : ""
                        color: repoButton.hovered ? theme.text : theme.textMuted
                        font.pixelSize: theme.fontSizeSmall
                        verticalAlignment: Text.AlignVCenter
                    }
                }

                background: Rectangle {
                    radius: theme.radius
                    color: repoButton.hovered ? theme.surfaceHover : "transparent"
                }
            }
        }
    }
}
