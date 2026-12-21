pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami
import "ProfileLogic.js" as ProfileLogic

ColumnLayout {
    id: trackRoot
    Layout.fillWidth: true
    spacing: Kirigami.Units.smallSpacing

    property var slotsModel: null
    property string bootWallpaperPath: ""

    signal addImagesRequested()
    signal addBlankSlotRequested()
    signal distributeEvenlyRequested()
    signal presetSelected(string preset)
    signal slotTimeEdited(int idx, string newTime)
    signal slotLabelEdited(int idx, string newLabel)
    signal imageAssigned(int idx, string imagePath, string thumbPath)
    signal pickImageRequested(int idx)
    signal moveLeftRequested(int idx)
    signal moveRightRequested(int idx)
    signal removeRequested(int idx)
    signal setAsBootWallpaperRequested(int idx, string imagePath)

    function i18nText(text) {
        return (typeof i18nd !== "undefined") ? i18nd("plasma_wallpaper_org.kde.plasma.9to5", text)
             : (typeof i18n !== "undefined") ? i18n(text) : text;
    }

    QQC2.Label {
        text: trackRoot.i18nText("Timeline")
        font.bold: true
        font.pointSize: 11
        Layout.leftMargin: Kirigami.Units.largeSpacing
        Layout.rightMargin: Kirigami.Units.largeSpacing
        Layout.topMargin: Kirigami.Units.smallSpacing
    }

    Flow {
        Layout.fillWidth: true
        Layout.leftMargin: Kirigami.Units.largeSpacing
        Layout.rightMargin: Kirigami.Units.largeSpacing
        spacing: Kirigami.Units.smallSpacing

        QQC2.Button {
            icon.name: "insert-image"
            text: trackRoot.i18nText("Add Images")
            onClicked: trackRoot.addImagesRequested()
        }

        QQC2.Button {
            icon.name: "list-add"
            text: trackRoot.i18nText("Add Blank Slot")
            onClicked: trackRoot.addBlankSlotRequested()
        }

        QQC2.Button {
            icon.name: "view-grid"
            text: trackRoot.i18nText("Distribute Evenly")
            enabled: trackRoot.slotsModel && trackRoot.slotsModel.count > 1
            onClicked: trackRoot.distributeEvenlyRequested()
        }

        QQC2.ComboBox {
            id: presetsComboBox
            model: [
                { text: trackRoot.i18nText("Apply a preset"), value: "none" },
                { text: trackRoot.i18nText("2-Stage (Day / Night)"), value: "2stage" },
                { text: trackRoot.i18nText("4-Stage (Dawn / Noon / Dusk / Night)"), value: "4stage" },
                { text: trackRoot.i18nText("8-Stage (3-hour intervals)"), value: "8stage" },
                { text: trackRoot.i18nText("16-Stage (90-minute intervals)"), value: "16stage" }
            ]
            textRole: "text"
            valueRole: "value"

            onActivated: {
                if (currentValue !== "none") {
                    trackRoot.presetSelected(currentValue);
                    presetsComboBox.currentIndex = 0;
                }
            }
        }
    }

    // Horizontal Scrollable Unified Timeline
    ListView {
        id: timelineListView
        objectName: "timelineListView"
        Layout.fillWidth: true
        Layout.leftMargin: Kirigami.Units.largeSpacing
        Layout.rightMargin: Kirigami.Units.largeSpacing
        implicitHeight: Kirigami.Units.gridUnit * 17
        orientation: ListView.Horizontal
        spacing: Kirigami.Units.largeSpacing
        clip: true
        boundsBehavior: Flickable.StopAtBounds

        model: trackRoot.slotsModel

        delegate: SlotCard {
            required property int index
            required property var model

            slotIndex: index
            totalSlots: trackRoot.slotsModel ? trackRoot.slotsModel.count : 0
            time: model.time
            label: model.label || ""
            imagePath: model.imagePath || ""
            thumbPath: model.thumbPath || ""
            isBootWallpaper: (trackRoot.bootWallpaperPath.length > 0 && Boolean(model.imagePath) && ProfileLogic.normalizePath(trackRoot.bootWallpaperPath) === ProfileLogic.normalizePath(model.imagePath))

            onSlotTimeEdited: (idx, newTime) => trackRoot.slotTimeEdited(idx, newTime)
            onSlotLabelEdited: (idx, newLabel) => trackRoot.slotLabelEdited(idx, newLabel)
            onImageAssigned: (idx, newImg, newThumb) => trackRoot.imageAssigned(idx, newImg, newThumb)
            onPickImageRequested: (idx) => trackRoot.pickImageRequested(idx)
            onMoveLeftRequested: (idx) => trackRoot.moveLeftRequested(idx)
            onMoveRightRequested: (idx) => trackRoot.moveRightRequested(idx)
            onRemoveRequested: (idx) => trackRoot.removeRequested(idx)
            onSetAsBootWallpaperRequested: (idx, img) => trackRoot.setAsBootWallpaperRequested(idx, img)
        }

        footer: Item {
            width: Kirigami.Units.gridUnit * 7.5 + Kirigami.Units.largeSpacing
            height: timelineListView.height

            Rectangle {
                anchors.left: parent.left
                anchors.leftMargin: Kirigami.Units.largeSpacing
                anchors.top: parent.top
                width: Kirigami.Units.gridUnit * 7.5
                height: Kirigami.Units.gridUnit * 14
                color: addSlotMouse.containsMouse
                    ? Kirigami.ColorUtils.linearInterpolation(Kirigami.Theme.alternateBackgroundColor, Kirigami.Theme.highlightColor, 0.08)
                    : Kirigami.Theme.alternateBackgroundColor
                border.color: addSlotMouse.containsMouse
                    ? Kirigami.Theme.highlightColor
                    : Kirigami.ColorUtils.linearInterpolation(Kirigami.Theme.backgroundColor, Kirigami.Theme.textColor, 0.15)
                radius: Kirigami.Units.cornerRadius

                ColumnLayout {
                    anchors.centerIn: parent
                    spacing: Kirigami.Units.smallSpacing

                    Kirigami.Icon {
                        Layout.alignment: Qt.AlignHCenter
                        implicitWidth: Kirigami.Units.iconSizes.medium
                        implicitHeight: Kirigami.Units.iconSizes.medium
                        source: "list-add"
                        opacity: addSlotMouse.containsMouse ? 1.0 : 0.7
                    }

                    QQC2.Label {
                        Layout.alignment: Qt.AlignHCenter
                        text: trackRoot.i18nText("Add Slot")
                        font.pixelSize: Math.round(Kirigami.Units.gridUnit * 0.65)
                        opacity: addSlotMouse.containsMouse ? 1.0 : 0.7
                    }
                }

                MouseArea {
                    id: addSlotMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: trackRoot.addBlankSlotRequested()
                }
            }
        }

        // Clamped wheel handler: scrolls horizontally only when overflow exists and respects bounds
        WheelHandler {
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            onWheel: (event) => {
                var maxScroll = Math.max(0, timelineListView.contentWidth - timelineListView.width);
                if (maxScroll <= 0) {
                    event.accepted = false;
                    return;
                }
                var delta = Math.abs(event.angleDelta.y) >= Math.abs(event.angleDelta.x)
                    ? -event.angleDelta.y
                    : -event.angleDelta.x;
                if (delta === 0) {
                    event.accepted = false;
                    return;
                }
                var step = (delta / 120.0) * (Kirigami.Units.gridUnit * 5);
                var nextX = Math.max(0, Math.min(maxScroll, timelineListView.contentX + step));
                if (nextX === timelineListView.contentX) {
                    event.accepted = false;
                    return;
                }
                timelineListView.contentX = nextX;
                event.accepted = true;
            }
        }

        QQC2.ScrollBar.horizontal: QQC2.ScrollBar {
            policy: timelineListView.contentWidth > timelineListView.width ? QQC2.ScrollBar.AlwaysOn : QQC2.ScrollBar.AsNeeded
        }
    }
}
