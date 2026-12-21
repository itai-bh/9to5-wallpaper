import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.plasma5support as P5Support
import "ProfileLogic.js" as ProfileLogic

ColumnLayout {
    id: root
    spacing: Kirigami.Units.smallSpacing

    property alias formLayout: profileManager

    // Properties injected by Plasma wallpaper configuration dialog
    property var configDialog: null
    property var wallpaperConfiguration: null
    property var parentLayout: null

    // Discover parent Kirigami.FormLayout from Plasma appearance container if available
    readonly property var discoveredParentLayout: {
        if (typeof appearanceRoot !== "undefined" && appearanceRoot && appearanceRoot.parentLayout) {
            return appearanceRoot.parentLayout;
        }
        if (root.parentLayout) {
            return root.parentLayout;
        }
        var p = root.parent;
        while (p) {
            if (p.parentLayout) return p.parentLayout;
            p = p.parent;
        }
        return null;
    }

    // Safe localization helper function
    function i18nText(text) {
        return (typeof i18nd !== "undefined") ? i18nd("plasma_wallpaper_org.kde.plasma.9to5", text)
             : (typeof i18n !== "undefined") ? i18n(text) : text;
    }

    // Properties prefixed with cfg_ are automatically bound by Plasma to main.xml
    property string cfg_ActiveProfile: "default-aurora"
    property alias cfg_EnableTransitions: displaySettings.enableTransitions
    property alias cfg_TransitionDuration: displaySettings.transitionDuration
    property int cfg_FillMode: Image.PreserveAspectCrop
    property alias cfg_FallbackColor: displaySettings.fallbackColor
    property alias cfg_DynamicAccentColor: displaySettings.dynamicAccentColor
    property int cfg_ProfileRevision: 0

    onCfg_ActiveProfileChanged: {
        if (!root.isRefreshing && profileManager.currentProfileId !== root.cfg_ActiveProfile) {
            profileManager.selectProfile(root.cfg_ActiveProfile);
            root.loadActiveProfile(root.cfg_ActiveProfile);
        }
    }

    // Pure console logging (never spawns a Python interpreter on UI events)
    function logMessage(level, msg) {
        if (level === "ERROR") {
            console.error("[9to5-wallpaper] [" + level + "] " + msg);
        } else if (level === "WARN") {
            console.warn("[9to5-wallpaper] [" + level + "] " + msg);
        } else {
            console.log("[9to5-wallpaper] [" + level + "] " + msg);
        }
    }

    function showError(msg) {
        root.errorMessage = msg;
        root.logMessage("ERROR", msg);
    }

    function clearError() {
        root.errorMessage = "";
    }

    function buildSyncLockscreenCommand(snapshot) {
        var s = snapshot || {
            profileId: profileManager.currentProfileId || root.cfg_ActiveProfile,
            fillMode: root.cfg_FillMode,
            transitions: root.cfg_EnableTransitions ? "true" : "false",
            duration: Math.round(root.cfg_TransitionDuration),
            fallbackColor: root.cfg_FallbackColor ? root.cfg_FallbackColor.toString() : "#1e1e2e",
            revision: root.cfg_ProfileRevision
        };
        return `python3 ${ProfileLogic.shq(root.helperScript)} sync-lockscreen --profile ${ProfileLogic.shq(s.profileId)} --fill-mode ${ProfileLogic.shq(s.fillMode)} --transitions ${ProfileLogic.shq(s.transitions)} --duration ${ProfileLogic.shq(Math.round(s.duration))} --fallback-color ${ProfileLogic.shq(s.fallbackColor)} --revision ${ProfileLogic.shq(s.revision)}`;
    }

    function collectSlotsSnapshot() {
        var slots = [];
        for (var i = 0; i < slotsListModel.count; i++) {
            var item = slotsListModel.get(i);
            slots.push({
                slotIndex: i,
                time: item.time,
                label: item.label || "",
                imagePath: item.imagePath || "",
                thumbPath: item.thumbPath || ""
            });
        }
        return slots;
    }

    function buildCurrentProfileObject(targetId, targetName) {
        var slots = root.collectSlotsSnapshot();
        var base = root.activeProfileData || {};
        var profileObj = {
            id: targetId,
            name: targetName || base.name || targetId,
            version: base.version || "1.0",
            source: base.source || "user-created",
            transitionDuration: (base.transitionDuration !== undefined) ? base.transitionDuration : Math.round(root.cfg_TransitionDuration),
            slots: slots
        };
        return profileObj;
    }

    function saveConfig() {
        saveDebounceTimer.stop();
        var profileId = profileManager.currentProfileId || root.cfg_ActiveProfile;
        var snapshot = {
            profileId: profileId,
            fillMode: root.cfg_FillMode,
            transitions: root.cfg_EnableTransitions ? "true" : "false",
            duration: Math.round(root.cfg_TransitionDuration),
            fallbackColor: root.cfg_FallbackColor ? root.cfg_FallbackColor.toString() : "#1e1e2e",
            revision: root.cfg_ProfileRevision
        };

        var syncCmd = root.buildSyncLockscreenCommand(snapshot);
        var innerCmd = syncCmd;
        var canSaveSlots = Boolean(
            profileId
            && !root.isLoadingProfile
            && root.loadedProfileId === profileId
            && root.slotsDirty
        );

        if (canSaveSlots) {
            var profileObj = root.buildCurrentProfileObject(profileId);
            root.activeProfileData = profileObj;
            root.slotsDirty = false;
            var payload = JSON.stringify(profileObj);
            innerCmd = `python3 ${ProfileLogic.shq(root.helperScript)} save-profile ${ProfileLogic.shq(profileId)} --payload ${ProfileLogic.shq(payload)} && ${syncCmd}`;
        }

        // Detach so closing the settings dialog on OK never kills save-profile / sync-lockscreen mid-flight
        var detachedCmd = `nohup sh -c ${ProfileLogic.shq(innerCmd)} </dev/null >/dev/null 2>&1 &`;
        root.logMessage("INFO", "saveConfig() committing profile '" + profileId + "' (saveSlots=" + canSaveSlots + ")");
        commandRunner.exec(detachedCmd);
    }

    function refreshBootWallpaper() {
        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} get-boot-wallpaper`, (res) => {
            if (res.exitCode === 0 && res.stdout.trim().length > 0) {
                try {
                    var resp = JSON.parse(res.stdout);
                    if (resp.status === "success" && resp.data && resp.data.imagePath) {
                        root.currentBootWallpaperPath = ProfileLogic.normalizePath(resp.data.imagePath);
                        root.logMessage("INFO", "Current boot wallpaper recognized: " + root.currentBootWallpaperPath);
                    } else {
                        root.currentBootWallpaperPath = "";
                    }
                } catch (e) {
                    root.logMessage("WARN", "Failed to parse boot wallpaper output: " + e);
                }
            }
        });
    }

    function setBootWallpaper(imagePath) {
        if (root.bootActionInFlight) {
            return;
        }
        if (!imagePath) {
            root.logMessage("WARN", "No image assigned to slot, cannot set as boot wallpaper");
            return;
        }
        var cleanImg = ProfileLogic.normalizePath(imagePath);
        root.bootActionInFlight = true;
        root.clearError();
        root.logMessage("INFO", "Requesting root permission to apply boot wallpaper: " + cleanImg);
        var cmd = `pkexec python3 ${ProfileLogic.shq(root.helperScript)} set-boot-wallpaper ${ProfileLogic.shq(cleanImg)}`;
        commandRunner.exec(cmd, (res) => {
            root.bootActionInFlight = false;
            if (res.exitCode === 0) {
                root.currentBootWallpaperPath = cleanImg;
                root.logMessage("INFO", "Boot wallpaper successfully applied to login manager!");
            } else if (res.exitCode === 126 || res.exitCode === 127) {
                root.logMessage("INFO", "Boot wallpaper authorization canceled by user");
            } else {
                root.showError(root.i18nText("Failed to apply boot wallpaper: ") + (res.stderr || res.stdout).trim());
            }
        });
    }

    function removeBootWallpaper() {
        if (root.bootActionInFlight) {
            return;
        }
        root.bootActionInFlight = true;
        root.clearError();
        root.logMessage("INFO", "Requesting root permission to remove boot wallpaper");
        var cmd = `pkexec python3 ${ProfileLogic.shq(root.helperScript)} remove-boot-wallpaper`;
        commandRunner.exec(cmd, (res) => {
            root.bootActionInFlight = false;
            if (res.exitCode === 0) {
                root.currentBootWallpaperPath = "";
                root.logMessage("INFO", "Boot wallpaper successfully removed from login manager!");
                // Clean up any legacy user marker unprivileged (outside pkexec)
                commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} clear-boot-marker`);
            } else if (res.exitCode === 126 || res.exitCode === 127) {
                root.logMessage("INFO", "Boot wallpaper removal canceled by user");
            } else {
                root.showError(root.i18nText("Failed to remove boot wallpaper: ") + (res.stderr || res.stdout).trim());
            }
        });
    }

    function toggleBootWallpaper(imagePath) {
        if (!imagePath) {
            root.logMessage("WARN", "No image assigned to slot, cannot set as boot wallpaper");
            return;
        }
        var cleanImg = ProfileLogic.normalizePath(imagePath);
        if (root.currentBootWallpaperPath === cleanImg) {
            root.removeBootWallpaper();
        } else {
            root.setBootWallpaper(cleanImg);
        }
    }

    // Internal path helpers (decoded filesystem paths)
    readonly property string helperScript: ProfileLogic.urlToPath(Qt.resolvedUrl("../scripts/helper.py"))

    // Internal Models and State
    property var activeProfileData: null
    property string loadedProfileId: ""
    property int profileLoadSeq: 0
    property bool isLoadingProfile: false
    property bool isRefreshing: false
    property bool attemptedDefaultInit: false
    property bool isSaving: false
    property var pendingSave: null
    property bool slotsDirty: false
    property bool bootActionInFlight: false
    property string currentBootWallpaperPath: ""
    property string errorMessage: ""

    ListModel {
        id: profilesListModel
    }

    ListModel {
        id: slotsListModel
    }

    Timer {
        id: saveDebounceTimer
        interval: 250
        repeat: false
        onTriggered: root.saveActiveProfile(true)
    }

    // Robust Process Executor with unique invocation keys to prevent callback collisions
    P5Support.DataSource {
        id: commandRunner
        engine: "executable"
        connectedSources: []

        property var callbacks: ({})
        property var outputs: ({})
        property int requestSeq: 0

        function exec(cmd, callback) {
            requestSeq += 1;
            var keyedCmd = cmd + " # 9to5-req-" + requestSeq;
            if (callback && typeof callback === "function") {
                callbacks[keyedCmd] = callback;
            }
            commandRunner.connectSource(keyedCmd);
        }

        onNewData: function(source, data) {
            if (!outputs[source]) {
                outputs[source] = { stdout: "", stderr: "" };
            }
            if (data["stdout"]) outputs[source].stdout += data["stdout"];
            if (data["stderr"]) outputs[source].stderr += data["stderr"];

            // Only complete when exit code is present
            if (data["exit code"] !== undefined) {
                var exitCode = data["exit code"];
                var stdout = outputs[source].stdout;
                var stderr = outputs[source].stderr;
                delete outputs[source];

                if (source in callbacks) {
                    var cb = callbacks[source];
                    delete callbacks[source];
                    cb({ stdout: stdout, stderr: stderr, exitCode: exitCode });
                }
                commandRunner.disconnectSource(source);
            }
        }
    }

    // -----------------------------------------------------------------------
    // Visual Sections
    // -----------------------------------------------------------------------

    Kirigami.InlineMessage {
        id: errorBanner
        Layout.fillWidth: true
        Layout.leftMargin: Kirigami.Units.largeSpacing
        Layout.rightMargin: Kirigami.Units.largeSpacing
        type: Kirigami.MessageType.Error
        text: root.errorMessage
        visible: root.errorMessage.length > 0
        showCloseButton: true
        onVisibleChanged: {
            if (!visible) {
                root.errorMessage = "";
            }
        }
    }

    ProfileManagerSection {
        id: profileManager
        parentLayout: root.discoveredParentLayout
        twinLayout: displaySettings
        profilesModel: profilesListModel
        slotsModel: slotsListModel

        onProfileSelected: (profileId) => {
            if (!root.isRefreshing) {
                saveDebounceTimer.stop();
                root.cfg_ActiveProfile = profileId;
                root.loadActiveProfile(profileId);
            }
        }
        onNewProfileRequested: dialogs.openNewProfileDialog()
        onDuplicateProfileRequested: root.duplicateCurrentProfile()
        onDeleteProfileRequested: {
            var currentId = profileManager.currentProfileId || root.cfg_ActiveProfile;
            if (!currentId || profilesListModel.count <= 1) return;
            dialogs.openDeleteConfirmDialog(currentId, profileManager.currentProfileText || currentId);
        }
        onImportHeicRequested: dialogs.openHeicImportDialog()
        onExportHeicRequested: dialogs.openHeicExportDialog(profileManager.currentProfileId)
    }

    Kirigami.Separator {
        Layout.fillWidth: true
    }

    TimelineTrackSection {
        id: timelineTrack
        slotsModel: slotsListModel
        bootWallpaperPath: root.currentBootWallpaperPath

        onAddImagesRequested: dialogs.openBulkImagesDialog()
        onAddBlankSlotRequested: root.addTimeSlot("12:00", "")
        onDistributeEvenlyRequested: root.distributeSlotsEvenly()
        onPresetSelected: (preset) => {
            var hasImages = false;
            for (var i = 0; i < slotsListModel.count; i++) {
                if (slotsListModel.get(i).imagePath) {
                    hasImages = true;
                    break;
                }
            }
            if (hasImages) {
                dialogs.openPresetConfirmDialog(preset);
            } else {
                root.applyPreset(preset);
            }
        }
        onSlotTimeEdited: (idx, newTime) => {
            if (idx < 0 || idx >= slotsListModel.count) return;
            slotsListModel.setProperty(idx, "time", newTime);
            root.sortAndSaveSlots(true);
        }
        onSlotLabelEdited: (idx, newLabel) => {
            if (idx < 0 || idx >= slotsListModel.count) return;
            slotsListModel.setProperty(idx, "label", newLabel);
            root.saveActiveProfile(true);
        }
        onImageAssigned: (idx, newImg, newThumb) => {
            if (idx < 0 || idx >= slotsListModel.count) return;
            slotsListModel.setProperty(idx, "imagePath", newImg);
            slotsListModel.setProperty(idx, "thumbPath", newThumb);
            root.saveActiveProfile(true);
        }
        onPickImageRequested: (idx) => dialogs.openSingleImageDialog(idx)
        onMoveLeftRequested: (idx) => root.swapSlots(idx, idx - 1)
        onMoveRightRequested: (idx) => root.swapSlots(idx, idx + 1)
        onRemoveRequested: (idx) => {
            if (idx < 0 || idx >= slotsListModel.count) return;
            slotsListModel.remove(idx);
            root.saveActiveProfile(true);
        }
        onSetAsBootWallpaperRequested: (idx, img) => root.toggleBootWallpaper(img)
    }

    Kirigami.Separator {
        Layout.fillWidth: true
    }

    DisplaySettingsSection {
        id: displaySettings
        parentLayout: root.discoveredParentLayout
        twinLayout: profileManager
        cfgFillMode: root.cfg_FillMode
        onFillModeSelected: (mode) => root.cfg_FillMode = mode
    }

    ConfigDialogs {
        id: dialogs

        onProfileCreateAccepted: (name) => root.createNewProfile(name)
        onDeleteProfileConfirmed: (profileId) => root.deleteProfileById(profileId)
        onPresetApplyConfirmed: (preset) => root.applyPreset(preset)
        onBulkImagesAccepted: (paths) => {
            var hadExistingSlots = slotsListModel.count > 0;
            for (var i = 0; i < paths.length; i++) {
                var p = paths[i];
                slotsListModel.append({
                    time: "12:00",
                    label: p.split("/").pop().replace(/\.[^/.]+$/, ""),
                    imagePath: p,
                    thumbPath: p
                });
            }
            if (!hadExistingSlots) {
                root.distributeSlotsEvenly();
            } else {
                root.sortAndSaveSlots(false);
            }
        }
        onSingleImageAccepted: (slotIdx, path) => {
            if (slotIdx >= 0 && slotIdx < slotsListModel.count) {
                root.logMessage("INFO", "Assigned image to slot " + slotIdx + ": " + path);
                slotsListModel.setProperty(slotIdx, "imagePath", path);
                slotsListModel.setProperty(slotIdx, "thumbPath", path);
                root.saveActiveProfile(true);
            }
        }
        onHeicImportAccepted: (cleanPath) => root.unpackHeicFile(cleanPath)
        onHeicExportAccepted: (profileId, targetPath) => root.packHeicFile(profileId, targetPath)
    }

    // -----------------------------------------------------------------------
    // Business Logic & Profile CRUD
    // -----------------------------------------------------------------------

    function refreshProfilesList(selectProfileId) {
        root.isRefreshing = true;
        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} list-profiles`, (result) => {
            try {
                var resp = JSON.parse(result.stdout);
                if (resp.status === "success" && resp.data && Array.isArray(resp.data.profiles)) {
                    var profiles = resp.data.profiles;

                    // First-run bootstrap: initialize default profile if none exist yet
                    if (profiles.length === 0 && !root.attemptedDefaultInit) {
                        root.attemptedDefaultInit = true;
                        root.logMessage("INFO", "No profiles found; initializing default profile...");
                        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} init-defaults`, (initRes) => {
                            if (initRes.exitCode === 0) {
                                root.refreshProfilesList("default-aurora");
                            } else {
                                root.isRefreshing = false;
                                root.showError(root.i18nText("Failed to initialize default profile: ") + (initRes.stderr || initRes.stdout).trim());
                            }
                        });
                        return;
                    }

                    profilesListModel.clear();
                    var foundIdx = -1;
                    var targetId = selectProfileId || root.cfg_ActiveProfile || (profiles.length > 0 ? profiles[0].id : "");

                    for (var i = 0; i < profiles.length; i++) {
                        var p = profiles[i];
                        profilesListModel.append({ id: p.id, name: p.name });
                        if (p.id === targetId) {
                            foundIdx = i;
                        }
                    }

                    if (foundIdx >= 0) {
                        profileManager.currentProfileIndex = foundIdx;
                    } else if (profilesListModel.count > 0) {
                        profileManager.currentProfileIndex = 0;
                        targetId = profilesListModel.get(0).id;
                    }

                    root.cfg_ActiveProfile = targetId;
                    root.isRefreshing = false;
                    root.logMessage("INFO", "Config ready, active profile: " + targetId + ", total profiles: " + profiles.length);
                    if (targetId) {
                        root.loadActiveProfile(targetId);
                    }
                } else {
                    root.isRefreshing = false;
                    root.showError(root.i18nText("Failed to load profiles: ") + (resp.error || "Unknown error"));
                }
            } catch (e) {
                root.isRefreshing = false;
                root.showError(root.i18nText("Failed to parse profile list: ") + e);
            }
        });
    }

    function loadActiveProfile(profileId) {
        if (!profileId) {
            root.activeProfileData = null;
            root.loadedProfileId = "";
            root.isLoadingProfile = false;
            slotsListModel.clear();
            return;
        }
        root.profileLoadSeq += 1;
        var seq = root.profileLoadSeq;
        root.isLoadingProfile = true;

        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} get-profile ${ProfileLogic.shq(profileId)}`, (result) => {
            if (seq !== root.profileLoadSeq) {
                return;
            }
            root.isLoadingProfile = false;
            if (result.exitCode === 0 && result.stdout.trim().length > 0) {
                try {
                    var resp = JSON.parse(result.stdout);
                    var data = (resp && resp.data) ? resp.data : resp;
                    root.activeProfileData = data;
                    root.loadedProfileId = data.id || profileId;
                    root.slotsDirty = false;
                    slotsListModel.clear();
                    if (data && data.slots) {
                        for (var i = 0; i < data.slots.length; i++) {
                            var s = data.slots[i];
                            slotsListModel.append({
                                time: s.time,
                                label: s.label || "",
                                imagePath: s.imagePath || "",
                                thumbPath: s.thumbPath || ""
                            });
                        }
                    }
                } catch (e) {
                    root.showError(root.i18nText("Failed to parse profile: ") + e);
                }
            } else {
                root.logMessage("WARN", "Failed to load profile '" + profileId + "': " + (result.stderr || result.stdout));
            }
        });
    }

    function scheduleDebouncedSave() {
        root.slotsDirty = true;
        saveDebounceTimer.restart();
    }

    function saveActiveProfile(bumpRevision) {
        if (bumpRevision === undefined) {
            bumpRevision = true;
        }
        saveDebounceTimer.stop();

        var profileId = profileManager.currentProfileId || root.cfg_ActiveProfile;
        if (!profileId || root.isLoadingProfile || root.loadedProfileId !== profileId) {
            return;
        }

        var profileObj = root.buildCurrentProfileObject(profileId);
        root.activeProfileData = profileObj;
        root.slotsDirty = true;

        var saveJob = {
            profileId: profileId,
            payload: JSON.stringify(profileObj),
            bumpRevision: bumpRevision
        };

        if (root.isSaving) {
            root.pendingSave = saveJob;
            return;
        }

        root._executeSaveJob(saveJob);
    }

    function _executeSaveJob(job) {
        root.isSaving = true;
        root.logMessage("INFO", "Saving active profile '" + job.profileId + "' (bumpRevision=" + job.bumpRevision + ")");
        var cmd = `python3 ${ProfileLogic.shq(root.helperScript)} save-profile ${ProfileLogic.shq(job.profileId)} --payload ${ProfileLogic.shq(job.payload)}`;
        commandRunner.exec(cmd, (result) => {
            root.isSaving = false;
            if (result.exitCode === 0) {
                root.slotsDirty = false;
                if (job.bumpRevision) {
                    root.cfg_ProfileRevision = root.cfg_ProfileRevision + 1;
                }
                root.logMessage("INFO", "Profile '" + job.profileId + "' saved successfully to disk");
            } else {
                root.showError(root.i18nText("Failed to save profile: ") + (result.stderr || result.stdout).trim());
            }

            if (root.pendingSave) {
                var nextJob = root.pendingSave;
                root.pendingSave = null;
                root._executeSaveJob(nextJob);
            }
        });
    }

    function sortAndSaveSlots(debounce) {
        var count = slotsListModel.count;
        if (count > 1) {
            // Reorder in place with move() so delegates, focus, scroll position, and thumbnails survive
            var entries = [];
            for (var i = 0; i < count; i++) {
                entries.push({
                    origIndex: i,
                    mins: ProfileLogic.parseTimeToMinutes(slotsListModel.get(i).time)
                });
            }

            var needsMove = false;
            for (var c = 1; c < entries.length; c++) {
                if (entries[c].mins < entries[c - 1].mins) {
                    needsMove = true;
                    break;
                }
            }

            if (needsMove) {
                entries.sort(function(a, b) {
                    if (a.mins !== b.mins) return a.mins - b.mins;
                    return a.origIndex - b.origIndex;
                });

                var currentOrder = [];
                for (var k = 0; k < count; k++) {
                    currentOrder.push(k);
                }

                for (var targetIdx = 0; targetIdx < entries.length; targetIdx++) {
                    var desiredOrig = entries[targetIdx].origIndex;
                    var fromIdx = currentOrder.indexOf(desiredOrig);
                    if (fromIdx !== targetIdx && fromIdx >= 0) {
                        slotsListModel.move(fromIdx, targetIdx, 1);
                        var moved = currentOrder.splice(fromIdx, 1)[0];
                        currentOrder.splice(targetIdx, 0, moved);
                    }
                }
            }
        }

        if (debounce) {
            root.scheduleDebouncedSave();
        } else {
            root.saveActiveProfile(true);
        }
    }

    function swapSlots(fromIdx, toIdx) {
        if (fromIdx < 0 || toIdx < 0 || fromIdx >= slotsListModel.count || toIdx >= slotsListModel.count) {
            return;
        }

        var itemA = slotsListModel.get(fromIdx);
        var itemB = slotsListModel.get(toIdx);

        var tempImg = itemA.imagePath;
        var tempThumb = itemA.thumbPath;
        var tempLabel = itemA.label;

        slotsListModel.setProperty(fromIdx, "imagePath", itemB.imagePath);
        slotsListModel.setProperty(fromIdx, "thumbPath", itemB.thumbPath);
        slotsListModel.setProperty(fromIdx, "label", itemB.label);

        slotsListModel.setProperty(toIdx, "imagePath", tempImg);
        slotsListModel.setProperty(toIdx, "thumbPath", tempThumb);
        slotsListModel.setProperty(toIdx, "label", tempLabel);

        root.saveActiveProfile(true);
    }

    function addTimeSlot(time, imagePath) {
        slotsListModel.append({
            time: time,
            label: "",
            imagePath: imagePath,
            thumbPath: imagePath
        });
        root.sortAndSaveSlots(false);
    }

    function distributeSlotsEvenly() {
        var count = slotsListModel.count;
        if (count === 0) return;
        var intervals = ProfileLogic.computeEvenIntervals(count);
        for (var i = 0; i < count; i++) {
            slotsListModel.setProperty(i, "time", intervals[i]);
        }
        root.saveActiveProfile(true);
    }

    function applyPreset(presetType) {
        slotsListModel.clear();
        var times = ProfileLogic.getPresetSlots(presetType);
        for (var k = 0; k < times.length; k++) {
            slotsListModel.append({
                time: times[k].time,
                label: times[k].label,
                imagePath: "",
                thumbPath: ""
            });
        }
        root.saveActiveProfile(true);
    }

    function generateUniqueProfileId(baseId) {
        var newId = baseId;
        var n = 2;
        var exists = function(id) {
            for (var i = 0; i < profilesListModel.count; i++) {
                if (profilesListModel.get(i).id === id) return true;
            }
            return false;
        };
        while (exists(newId)) {
            newId = baseId + "-" + (n++);
        }
        return newId;
    }

    function createNewProfile(name) {
        var baseId = ProfileLogic.sanitizeProfileId(name);
        var newId = root.generateUniqueProfileId(baseId);
        var newObj = {
            id: newId,
            name: name,
            version: "1.0",
            source: "user-created",
            transitionDuration: Math.round(root.cfg_TransitionDuration),
            slots: [
                { slotIndex: 0, time: "06:00", label: "Morning", imagePath: "", thumbPath: "" },
                { slotIndex: 1, time: "12:00", label: "Noon", imagePath: "", thumbPath: "" },
                { slotIndex: 2, time: "18:00", label: "Sunset", imagePath: "", thumbPath: "" },
                { slotIndex: 3, time: "22:00", label: "Night", imagePath: "", thumbPath: "" }
            ]
        };

        root.clearError();
        var payload = JSON.stringify(newObj);
        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} save-profile ${ProfileLogic.shq(newId)} --payload ${ProfileLogic.shq(payload)}`, (result) => {
            if (result.exitCode === 0) {
                root.cfg_ProfileRevision = root.cfg_ProfileRevision + 1;
                root.refreshProfilesList(newId);
            } else {
                root.showError(root.i18nText("Failed to create profile: ") + (result.stderr || result.stdout).trim());
            }
        });
    }

    function duplicateCurrentProfile() {
        var currentId = profileManager.currentProfileId || root.cfg_ActiveProfile;
        if (!currentId) return;
        var baseId = currentId + "-copy";
        var newId = root.generateUniqueProfileId(baseId);
        var newName = (profileManager.currentProfileText || currentId) + " (Copy)";

        // Clone directly from live slotsListModel so unsaved/recent edits are preserved
        var cloned = root.buildCurrentProfileObject(newId, newName);
        root.clearError();
        var payload = JSON.stringify(cloned);
        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} save-profile ${ProfileLogic.shq(newId)} --payload ${ProfileLogic.shq(payload)}`, (result) => {
            if (result.exitCode === 0) {
                root.cfg_ProfileRevision = root.cfg_ProfileRevision + 1;
                root.refreshProfilesList(newId);
            } else {
                root.showError(root.i18nText("Failed to duplicate profile: ") + (result.stderr || result.stdout).trim());
            }
        });
    }

    function deleteProfileById(currentId) {
        if (!currentId || profilesListModel.count <= 1) return;

        var nextId = "";
        var currentIndex = profileManager.currentProfileIndex;
        if (currentIndex >= 0) {
            if (currentIndex + 1 < profilesListModel.count) {
                nextId = profilesListModel.get(currentIndex + 1).id;
            } else if (currentIndex - 1 >= 0) {
                nextId = profilesListModel.get(currentIndex - 1).id;
            }
        }
        if (!nextId) {
            for (var i = 0; i < profilesListModel.count; i++) {
                var item = profilesListModel.get(i);
                if (item.id !== currentId) {
                    nextId = item.id;
                    break;
                }
            }
        }

        // Check whether the active boot wallpaper belongs to the profile being deleted
        var deletedOwnsBoot = false;
        if (root.currentBootWallpaperPath) {
            for (var s = 0; s < slotsListModel.count; s++) {
                var slotImg = ProfileLogic.normalizePath(slotsListModel.get(s).imagePath);
                if (slotImg && slotImg === ProfileLogic.normalizePath(root.currentBootWallpaperPath)) {
                    deletedOwnsBoot = true;
                    break;
                }
            }
        }

        root.clearError();
        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} delete-profile ${ProfileLogic.shq(currentId)}`, (result) => {
            if (result.exitCode === 0) {
                root.cfg_ProfileRevision = root.cfg_ProfileRevision + 1;
                root.refreshProfilesList(nextId);
                if (deletedOwnsBoot) {
                    root.refreshBootWallpaper();
                }
            } else {
                root.showError(root.i18nText("Failed to delete profile: ") + (result.stderr || result.stdout).trim());
            }
        });
    }

    function unpackHeicFile(cleanPath) {
        root.logMessage("INFO", "Importing HEIC preset from: " + cleanPath);
        root.clearError();
        profileManager.isBusy = true;

        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} unpack-heic ${ProfileLogic.shq(cleanPath)}`, (result) => {
            profileManager.isBusy = false;
            try {
                var resp = JSON.parse(result.stdout);
                if (resp.status === "success") {
                    root.logMessage("INFO", "HEIC unpack succeeded, loading profile: " + resp.data.profileId);
                    root.cfg_ProfileRevision = root.cfg_ProfileRevision + 1;
                    root.refreshProfilesList(resp.data.profileId);
                } else {
                    root.showError(root.i18nText("HEIC import failed: ") + (resp.error || "Unknown error"));
                }
            } catch (e) {
                root.showError(root.i18nText("Failed to import HEIC file: ") + (result.stderr || e));
            }
        });
    }

    function packHeicFile(profileId, targetPath) {
        root.clearError();
        profileManager.isBusy = true;
        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} pack-heic --profile ${ProfileLogic.shq(profileId)} -o ${ProfileLogic.shq(targetPath)}`, (result) => {
            profileManager.isBusy = false;
            try {
                var resp = JSON.parse(result.stdout);
                if (resp.status === "success") {
                    root.logMessage("INFO", "Successfully exported HEIC to: " + resp.data.outputFile);
                } else {
                    root.showError(root.i18nText("HEIC export failed: ") + (resp.error || "Unknown error"));
                }
            } catch (e) {
                root.showError(root.i18nText("Failed to export HEIC file: ") + (result.stderr || e));
            }
        });
    }

    Component.onCompleted: {
        root.refreshProfilesList(root.cfg_ActiveProfile || "");
        root.refreshBootWallpaper();
    }
}
