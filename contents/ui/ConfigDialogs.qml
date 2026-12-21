import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import QtQuick.Dialogs as QtDialogs
import org.kde.kirigami as Kirigami
import "ProfileLogic.js" as ProfileLogic

Item {
    id: dialogsRoot

    property int targetSlotForSinglePicker: -1
    property string activeExportProfileId: ""
    property string pendingDeleteProfileId: ""
    property string pendingDeleteProfileName: ""
    property string pendingPresetType: ""

    signal profileCreateAccepted(string name)
    signal deleteProfileConfirmed(string profileId)
    signal presetApplyConfirmed(string presetType)
    signal bulkImagesAccepted(var paths)
    signal singleImageAccepted(int slotIndex, string path)
    signal heicImportAccepted(string path)
    signal heicExportAccepted(string profileId, string targetPath)

    function i18nText(text) {
        return (typeof i18nd !== "undefined") ? i18nd("plasma_wallpaper_org.kde.plasma.9to5", text)
             : (typeof i18n !== "undefined") ? i18n(text) : text;
    }

    function openNewProfileDialog() {
        newProfileNameField.text = "";
        newProfileDialog.open();
    }

    function openDeleteConfirmDialog(profileId, profileName) {
        pendingDeleteProfileId = profileId;
        pendingDeleteProfileName = profileName;
        deleteConfirmDialog.open();
    }

    function openPresetConfirmDialog(presetType) {
        pendingPresetType = presetType;
        presetConfirmDialog.open();
    }

    function openBulkImagesDialog() {
        bulkImagesDialog.open();
    }

    function openSingleImageDialog(slotIndex) {
        targetSlotForSinglePicker = slotIndex;
        singleImageDialog.open();
    }

    function openHeicImportDialog() {
        heicImportDialog.open();
    }

    function openHeicExportDialog(profileId) {
        activeExportProfileId = profileId;
        heicExportDialog.open();
    }

    // 1. New Profile Dialog (centered on overlay, Enter-to-submit, auto-focused)
    QQC2.Dialog {
        id: newProfileDialog
        parent: QQC2.Overlay.overlay
        anchors.centerIn: parent
        title: dialogsRoot.i18nText("Create New Profile")
        standardButtons: QQC2.Dialog.Ok | QQC2.Dialog.Cancel
        modal: true

        ColumnLayout {
            spacing: Kirigami.Units.largeSpacing

            QQC2.Label {
                text: dialogsRoot.i18nText("Profile Name:")
            }

            QQC2.TextField {
                id: newProfileNameField
                placeholderText: dialogsRoot.i18nText("My Dynamic Wallpaper")
                Layout.fillWidth: true
                Layout.minimumWidth: Kirigami.Units.gridUnit * 16
                onAccepted: newProfileDialog.accept()
            }
        }

        onOpened: newProfileNameField.forceActiveFocus()

        onAccepted: {
            var name = newProfileNameField.text.trim();
            if (name.length > 0) {
                dialogsRoot.profileCreateAccepted(name);
                newProfileNameField.text = "";
            }
        }
    }

    // 2. Confirm Profile Delete Dialog
    QQC2.Dialog {
        id: deleteConfirmDialog
        parent: QQC2.Overlay.overlay
        anchors.centerIn: parent
        title: dialogsRoot.i18nText("Delete Profile?")
        standardButtons: QQC2.Dialog.Ok | QQC2.Dialog.Cancel
        modal: true

        QQC2.Label {
            text: dialogsRoot.i18nText("Permanently delete profile") + " \"" + dialogsRoot.pendingDeleteProfileName + "\"?"
            wrapMode: Text.WordWrap
        }

        onAccepted: {
            var pid = dialogsRoot.pendingDeleteProfileId;
            dialogsRoot.pendingDeleteProfileId = "";
            dialogsRoot.pendingDeleteProfileName = "";
            if (pid) {
                dialogsRoot.deleteProfileConfirmed(pid);
            }
        }

        onRejected: {
            dialogsRoot.pendingDeleteProfileId = "";
            dialogsRoot.pendingDeleteProfileName = "";
        }
    }

    // 3. Confirm Preset Overwrite Dialog
    QQC2.Dialog {
        id: presetConfirmDialog
        parent: QQC2.Overlay.overlay
        anchors.centerIn: parent
        title: dialogsRoot.i18nText("Replace Current Timeline?")
        standardButtons: QQC2.Dialog.Ok | QQC2.Dialog.Cancel
        modal: true

        QQC2.Label {
            text: dialogsRoot.i18nText("Applying a preset will replace all existing slots and remove their assigned images.")
            wrapMode: Text.WordWrap
        }

        onAccepted: {
            var preset = dialogsRoot.pendingPresetType;
            dialogsRoot.pendingPresetType = "";
            if (preset) {
                dialogsRoot.presetApplyConfirmed(preset);
            }
        }

        onRejected: {
            dialogsRoot.pendingPresetType = "";
        }
    }

    // 4. Bulk Add Images Dialog
    QtDialogs.FileDialog {
        id: bulkImagesDialog
        title: dialogsRoot.i18nText("Select Images to Add to Timeline")
        fileMode: QtDialogs.FileDialog.OpenFiles
        nameFilters: [
            dialogsRoot.i18nText("Image Files (*.jpg *.jpeg *.png *.webp *.avif *.heic)"),
            dialogsRoot.i18nText("All Files (*)")
        ]

        onAccepted: {
            if (selectedFiles && selectedFiles.length > 0) {
                var cleanPaths = [];
                for (var i = 0; i < selectedFiles.length; i++) {
                    cleanPaths.push(ProfileLogic.urlToPath(selectedFiles[i]));
                }
                dialogsRoot.bulkImagesAccepted(cleanPaths);
            }
        }
    }

    // 5. Single Image Picker Dialog
    QtDialogs.FileDialog {
        id: singleImageDialog
        title: dialogsRoot.i18nText("Select Wallpaper Image for Slot")
        fileMode: QtDialogs.FileDialog.OpenFile
        nameFilters: [
            dialogsRoot.i18nText("Image Files (*.jpg *.jpeg *.png *.webp *.avif *.heic)"),
            dialogsRoot.i18nText("All Files (*)")
        ]

        onAccepted: {
            if (selectedFile && dialogsRoot.targetSlotForSinglePicker >= 0) {
                var cleanPath = ProfileLogic.urlToPath(selectedFile);
                var slotIdx = dialogsRoot.targetSlotForSinglePicker;
                dialogsRoot.targetSlotForSinglePicker = -1;
                dialogsRoot.singleImageAccepted(slotIdx, cleanPath);
            }
        }

        onRejected: {
            dialogsRoot.targetSlotForSinglePicker = -1;
        }
    }

    // 6. HEIC Import Dialog
    QtDialogs.FileDialog {
        id: heicImportDialog
        title: dialogsRoot.i18nText("Select Apple Dynamic .heic Wallpaper")
        fileMode: QtDialogs.FileDialog.OpenFile
        nameFilters: [
            dialogsRoot.i18nText("Apple Dynamic Wallpaper (*.heic *.HEIC)"),
            dialogsRoot.i18nText("All Files (*)")
        ]

        onAccepted: {
            if (selectedFile) {
                var cleanPath = ProfileLogic.urlToPath(selectedFile);
                dialogsRoot.heicImportAccepted(cleanPath);
            }
        }
    }

    // 7. HEIC Export Dialog
    QtDialogs.FileDialog {
        id: heicExportDialog
        title: dialogsRoot.i18nText("Export Dynamic Wallpaper to .heic")
        fileMode: QtDialogs.FileDialog.SaveFile
        nameFilters: [
            dialogsRoot.i18nText("Apple Dynamic Wallpaper (*.heic)"),
            dialogsRoot.i18nText("All Files (*)")
        ]

        onAccepted: {
            if (selectedFile) {
                var targetPath = ProfileLogic.urlToPath(selectedFile);
                if (!targetPath.toLowerCase().endsWith(".heic")) {
                    targetPath += ".heic";
                }
                dialogsRoot.heicExportAccepted(dialogsRoot.activeExportProfileId, targetPath);
            }
        }
    }
}
