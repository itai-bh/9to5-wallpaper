import QtQuick
import QtCore
import org.kde.plasma.plasmoid
import org.kde.plasma.plasma5support as P5Support
import "ProfileLogic.js" as ProfileLogic

WallpaperItem {
    id: root

    // Safe configuration accessors with robust defaults
    readonly property var cfg: root.configuration || null
    readonly property color cfgFallbackColor: (cfg && cfg.FallbackColor) ? cfg.FallbackColor : "#1e1e2e"
    readonly property bool cfgDynamicAccentColor: (cfg && cfg.DynamicAccentColor !== undefined) ? cfg.DynamicAccentColor : true
    readonly property bool cfgEnableTransitions: (cfg && cfg.EnableTransitions !== undefined) ? cfg.EnableTransitions : true
    readonly property int cfgFillMode: (cfg && cfg.FillMode !== undefined) ? cfg.FillMode : Image.PreserveAspectCrop
    readonly property int cfgTransitionDuration: (cfg && cfg.TransitionDuration !== undefined) ? cfg.TransitionDuration : 1500
    readonly property string cfgActiveProfile: (cfg && cfg.ActiveProfile) ? cfg.ActiveProfile : "default-aurora"
    readonly property int cfgProfileRevision: (cfg && cfg.ProfileRevision !== undefined) ? cfg.ProfileRevision : 0

    // Let Plasma extract the dominant wallpaper color when DynamicAccentColor is enabled
    accentColor: cfgDynamicAccentColor ? "transparent" : cfgFallbackColor

    // Path constants (decoded filesystem paths)
    readonly property string profilesDir: ProfileLogic.urlToPath(StandardPaths.writableLocation(StandardPaths.GenericDataLocation) + "/9to5-wallpaper/profiles")
    readonly property string helperScript: ProfileLogic.urlToPath(Qt.resolvedUrl("../scripts/helper.py"))

    // Bounded decode dimensions to avoid massive RAM/VRAM usage on 5K/6K images
    readonly property real dpr: Screen.devicePixelRatio || 1.0
    readonly property int effWidth: Math.ceil((root.width > 0 ? root.width : Screen.width) * dpr)
    readonly property int effHeight: Math.ceil((root.height > 0 ? root.height : Screen.height) * dpr)
    readonly property bool useBoundedSourceSize: root.cfgFillMode !== Image.Pad && effWidth > 0 && effHeight > 0
    readonly property size boundedSourceSize: root.cfgFillMode === Image.PreserveAspectCrop
        ? Qt.size(Math.max(effWidth, effHeight), Math.max(effWidth, effHeight))
        : Qt.size(effWidth, effHeight)

    // Internal State
    property var activeProfile: null
    property var sortedSlots: []
    property var currentSlot: null
    property string currentImagePath: ""
    property string pendingImagePath: ""
    property bool pendingAnimate: false
    property bool pendingForceReload: false
    property bool activeIsA: true
    property int appliedProfileRevision: -1
    property bool isInitialized: false
    property bool isCompleted: false
    property bool timeEngineActive: false
    property int profileRequestSeq: 0

    onCfgActiveProfileChanged: {
        if (root.isCompleted) {
            root.scheduleReload();
        }
    }

    onCfgProfileRevisionChanged: {
        if (root.isCompleted) {
            root.scheduleReload();
        }
    }

    onCfgDynamicAccentColorChanged: {
        if (root.isInitialized && root.cfgDynamicAccentColor && Qt.colorEqual(root.accentColor, "transparent")) {
            root.accentColorChanged();
        }
    }

    function frontImage() {
        return root.activeIsA ? imageA : imageB;
    }

    function backImage() {
        return root.activeIsA ? imageB : imageA;
    }

    function notifyAccentColor() {
        if (root.cfgDynamicAccentColor && Qt.colorEqual(root.accentColor, "transparent")) {
            root.accentColorChanged();
        }
    }

    function scheduleReload() {
        reloadCoalesceTimer.restart();
    }

    // Coalesces duplicate property-change + valueChanged notifications into one reload
    Timer {
        id: reloadCoalesceTimer
        interval: 15
        repeat: false
        onTriggered: root.reloadProfile()
    }

    // Base background fallback
    Rectangle {
        id: fallbackBackground
        anchors.fill: parent
        color: root.cfgFallbackColor
        z: 0
    }

    // Ping-Pong Dual-Buffer Layer A
    Image {
        id: imageA
        anchors.fill: parent
        fillMode: root.cfgFillMode
        sourceSize: root.useBoundedSourceSize ? root.boundedSourceSize : undefined
        autoTransform: true
        asynchronous: true
        cache: false
        opacity: 1.0
        z: 1

        onStatusChanged: {
            if (status === Image.Ready) {
                if (!root.activeIsA && root.pendingImagePath.length > 0) {
                    root.onIncomingImageReady(imageA);
                } else if (root.activeIsA) {
                    root.logMessage("INFO", "Active image ready: " + source);
                    root.notifyAccentColor();
                }
            } else if (status === Image.Error) {
                root.logMessage("ERROR", "Image A failed to load: " + source);
                if (!root.activeIsA && root.pendingImagePath.length > 0) {
                    root.onIncomingImageError(imageA);
                }
            }
        }
    }

    // Ping-Pong Dual-Buffer Layer B
    Image {
        id: imageB
        anchors.fill: parent
        fillMode: root.cfgFillMode
        sourceSize: root.useBoundedSourceSize ? root.boundedSourceSize : undefined
        autoTransform: true
        asynchronous: true
        cache: false
        opacity: 0.0
        z: 2

        onStatusChanged: {
            if (status === Image.Ready) {
                if (root.activeIsA && root.pendingImagePath.length > 0) {
                    root.onIncomingImageReady(imageB);
                } else if (!root.activeIsA) {
                    root.logMessage("INFO", "Active image ready: " + source);
                    root.notifyAccentColor();
                }
            } else if (status === Image.Error) {
                root.logMessage("ERROR", "Image B failed to load: " + source);
                if (root.activeIsA && root.pendingImagePath.length > 0) {
                    root.onIncomingImageError(imageB);
                }
            }
        }
    }

    // Standalone crossfade animation targeting whichever buffer is currently incoming
    NumberAnimation {
        id: fadeAnimation
        property: "opacity"
        from: 0.0
        to: 1.0
        duration: Math.max(100, root.cfgTransitionDuration)
        easing.type: Easing.InOutQuad
        onFinished: root.completeTransition()
    }

    function onIncomingImageReady(img) {
        if (img !== root.backImage()) {
            return;
        }
        root.logMessage("INFO", "Incoming image ready: " + img.source);
        if (root.pendingAnimate && root.cfgEnableTransitions && root.cfgTransitionDuration > 0) {
            img.z = 2;
            img.opacity = 0.0;
            root.frontImage().z = 1;
            fadeAnimation.stop();
            fadeAnimation.target = img;
            fadeAnimation.start();
        } else {
            root.completeTransition();
        }
    }

    function onIncomingImageError(img) {
        fadeAnimation.stop();
        if (img === root.backImage()) {
            img.opacity = 0.0;
            img.source = "";
        }
        root.pendingImagePath = "";
        root.pendingAnimate = false;
        root.pendingForceReload = false;
    }

    function completeTransition() {
        var oldFront = root.frontImage();
        var newFront = root.backImage();

        newFront.z = 1;
        newFront.opacity = 1.0;

        oldFront.z = 2;
        oldFront.opacity = 0.0;
        oldFront.source = "";

        root.activeIsA = !root.activeIsA;
        if (root.pendingImagePath.length > 0) {
            root.currentImagePath = root.pendingImagePath;
        }
        root.pendingImagePath = "";
        root.pendingAnimate = false;
        root.pendingForceReload = false;
        root.notifyAccentColor();
    }

    function clearDisplayedWallpaper() {
        fadeAnimation.stop();
        root.pendingImagePath = "";
        root.pendingAnimate = false;
        root.pendingForceReload = false;
        imageA.source = "";
        imageA.opacity = 1.0;
        imageA.z = 1;
        imageB.source = "";
        imageB.opacity = 0.0;
        imageB.z = 2;
        root.activeIsA = true;
        root.currentImagePath = "";
    }

    function applyImage(rawImagePath, animate, forceReload) {
        var normPath = ProfileLogic.normalizePath(rawImagePath);
        if (!normPath) {
            root.clearDisplayedWallpaper();
            return;
        }

        var targetUrl = ProfileLogic.pathToFileUrl(normPath);
        var front = root.frontImage();
        var back = root.backImage();

        if (!forceReload && normPath === root.currentImagePath && front.source.toString() === targetUrl && root.pendingImagePath === "") {
            return;
        }

        if (!forceReload && normPath === root.pendingImagePath) {
            return;
        }

        // Stop any in-flight crossfade before mutating buffers
        fadeAnimation.stop();
        root.pendingImagePath = normPath;
        root.pendingAnimate = Boolean(animate && root.isInitialized && root.cfgEnableTransitions && root.cfgTransitionDuration > 0);
        root.pendingForceReload = Boolean(forceReload);

        if (!root.isInitialized) {
            root.isInitialized = true;
            front.z = 1;
            front.opacity = 1.0;
            back.z = 2;
            back.opacity = 0.0;
            back.source = "";
            if (forceReload) {
                front.source = "";
            }
            front.source = targetUrl;
            root.currentImagePath = normPath;
            root.pendingImagePath = "";
            root.pendingAnimate = false;
            root.pendingForceReload = false;
            return;
        }

        back.z = 2;
        back.opacity = 0.0;
        front.z = 1;
        front.opacity = 1.0;
        if (forceReload || back.source.toString() === targetUrl) {
            back.source = "";
        }
        back.source = targetUrl;

        // If Qt already reports Ready synchronously, trigger transition right away
        if (back.status === Image.Ready) {
            root.onIncomingImageReady(back);
        }
    }

    // External URL / File Dragged onto Desktop
    onOpenUrlRequested: (url) => {
        var path = ProfileLogic.urlToPath(url);
        if (path.toLowerCase().endsWith(".heic")) {
            root.logMessage("INFO", "Importing dropped HEIC dynamic wallpaper: " + path);
            commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} unpack-heic ${ProfileLogic.shq(path)}`, (result) => {
                try {
                    var resp = JSON.parse(result.stdout);
                    if (resp.status === "success" && root.cfg) {
                        root.cfg.ActiveProfile = resp.data.profileId;
                        root.cfg.ProfileRevision = (root.cfg.ProfileRevision || 0) + 1;
                        root.cfg.writeConfig();
                    }
                } catch (e) {
                    root.logMessage("ERROR", "Failed to parse unpack output: " + e);
                }
            });
        }
    }

    // -----------------------------------------------------------------------
    // Adaptive Delta Scheduling & Wake-from-Sleep Resync Engine
    // -----------------------------------------------------------------------

    // Event-Delta Timer: Sleeps until the exact millisecond of the next transition
    Timer {
        id: deltaTimer
        repeat: false
        interval: 60000
        onTriggered: {
            root.updateScheduledSlot(true);
        }
    }

    // Plasma time engine provides minute-aligned ticks and instant clockSkewed wake-from-sleep events
    P5Support.DataSource {
        id: timeSource
        engine: "time"
        connectedSources: ["Local"]
        interval: 60000
        intervalAlignment: P5Support.Types.AlignToMinute
        onNewData: {
            root.timeEngineActive = true;
            root.checkClockSync();
        }
    }

    // Fallback heartbeat strictly when time engine has not delivered data
    Timer {
        id: heartbeatTimer
        interval: 60000
        repeat: true
        running: !root.timeEngineActive
        onTriggered: {
            root.checkClockSync();
        }
    }

    // Helper process executor with unique invocation keys to prevent callback collisions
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
    // Core Logic Functions
    // -----------------------------------------------------------------------

    function logMessage(level, msg) {
        if (level === "ERROR") {
            console.error("[9to5-wallpaper] [" + level + "] " + msg);
        } else if (level === "WARN") {
            console.warn("[9to5-wallpaper] [" + level + "] " + msg);
        } else {
            console.log("[9to5-wallpaper] [" + level + "] " + msg);
        }
    }

    function timeToMinutes(timeStr) {
        return ProfileLogic.parseTimeToMinutes(timeStr);
    }

    function sortProfileSlots() {
        if (!root.activeProfile || !root.activeProfile.slots || root.activeProfile.slots.length === 0) {
            root.sortedSlots = [];
            return;
        }
        root.sortedSlots = ProfileLogic.sortSlots(root.activeProfile.slots);
    }

    function applyLoadedProfile(data, reqSeq) {
        if (reqSeq !== root.profileRequestSeq) {
            return;
        }
        root.activeProfile = data;
        root.sortProfileSlots();
        root.updateScheduledSlot(false);
    }

    function loadProfileViaHelper(profileId, reqSeq) {
        commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} get-profile ${ProfileLogic.shq(profileId)}`, (result) => {
            if (reqSeq !== root.profileRequestSeq) {
                return;
            }
            if (result.exitCode === 0 && result.stdout.trim().length > 0) {
                try {
                    var resp = JSON.parse(result.stdout);
                    if (resp.status === "success" && resp.data) {
                        root.logMessage("INFO", "Active profile loaded via helper: " + resp.data.id + " (" + (resp.data.slots ? resp.data.slots.length : 0) + " slots)");
                        root.applyLoadedProfile(resp.data, reqSeq);
                        return;
                    }
                } catch (e) {
                    root.logMessage("WARN", "Failed to parse get-profile JSON: " + e);
                }
            }

            // Fallback to bootstrap defaults (non-destructive if default-aurora exists)
            root.logMessage("WARN", "Profile '" + profileId + "' unavailable, initializing defaults...");
            commandRunner.exec(`python3 ${ProfileLogic.shq(root.helperScript)} init-defaults`, (initRes) => {
                if (reqSeq !== root.profileRequestSeq) {
                    return;
                }
                try {
                    var res = JSON.parse(initRes.stdout);
                    if (res.status === "success" && res.data && res.data.profile) {
                        root.logMessage("INFO", "Default profile ready with " + (res.data.profile.slots ? res.data.profile.slots.length : 0) + " slots");
                        root.applyLoadedProfile(res.data.profile, reqSeq);
                    }
                } catch (err) {
                    root.logMessage("ERROR", "Failed to initialize default profile: " + err);
                }
            });
        });
    }

    function tryLoadSynchronousProfile(profileId, reqSeq) {
        try {
            var profileUrl = ProfileLogic.pathToFileUrl(root.profilesDir + "/" + profileId + ".json");
            var xhr = new XMLHttpRequest();
            xhr.open("GET", profileUrl, false);
            xhr.send();
            if ((xhr.status === 200 || xhr.status === 0) && xhr.responseText && xhr.responseText.length > 0) {
                var data = JSON.parse(xhr.responseText);
                if (data && data.slots) {
                    root.logMessage("INFO", "Synchronous profile loaded on frame 0: " + profileId);
                    root.applyLoadedProfile(data, reqSeq);
                    return true;
                }
            }
        } catch (e) {
            // Non-fatal, fall back to async helper process
        }
        return false;
    }

    function tryLoadAsyncProfile(profileId, reqSeq) {
        try {
            var profileUrl = ProfileLogic.pathToFileUrl(root.profilesDir + "/" + profileId + ".json");
            var xhr = new XMLHttpRequest();
            xhr.onreadystatechange = function() {
                if (xhr.readyState !== XMLHttpRequest.DONE) {
                    return;
                }
                if (reqSeq !== root.profileRequestSeq) {
                    return;
                }
                if ((xhr.status === 200 || xhr.status === 0) && xhr.responseText && xhr.responseText.length > 0) {
                    try {
                        var data = JSON.parse(xhr.responseText);
                        if (data && data.slots) {
                            root.logMessage("INFO", "Async profile loaded: " + profileId);
                            root.applyLoadedProfile(data, reqSeq);
                            return;
                        }
                    } catch (e) {
                        root.logMessage("WARN", "Failed to parse async profile JSON: " + e);
                    }
                }
                root.loadProfileViaHelper(profileId, reqSeq);
            };
            xhr.open("GET", profileUrl, true);
            xhr.send();
        } catch (e) {
            root.loadProfileViaHelper(profileId, reqSeq);
        }
    }

    function reloadProfile() {
        var profileId = root.cfgActiveProfile;
        root.profileRequestSeq += 1;
        var reqSeq = root.profileRequestSeq;
        root.logMessage("INFO", "reloadProfile() requested for profile: " + profileId);

        // Synchronous XHR is used ONLY on frame 0 startup/lockscreen to prevent black flash
        if (!root.isInitialized) {
            if (root.tryLoadSynchronousProfile(profileId, reqSeq)) {
                return;
            }
            root.loadProfileViaHelper(profileId, reqSeq);
            return;
        }

        // Subsequent runtime reloads never block plasmashell's main thread
        root.tryLoadAsyncProfile(profileId, reqSeq);
    }

    function findActiveSlotIndex(slots, currentMins) {
        var activeIdx = -1;
        for (var i = 0; i < slots.length; i++) {
            if (root.timeToMinutes(slots[i].time) <= currentMins) {
                activeIdx = i;
            } else {
                break;
            }
        }
        return activeIdx === -1 ? (slots.length - 1) : activeIdx;
    }

    function updateScheduledSlot(animate) {
        if (!root.sortedSlots || root.sortedSlots.length === 0) {
            deltaTimer.stop();
            root.currentSlot = null;
            root.appliedProfileRevision = root.cfgProfileRevision;
            root.clearDisplayedWallpaper();
            root.isInitialized = true;
            return;
        }

        var slots = root.sortedSlots;
        var now = new Date();
        var currentMins = now.getHours() * 60 + now.getMinutes();
        var currentSecs = now.getSeconds();
        var currentMillis = now.getMilliseconds();

        var activeIdx = root.findActiveSlotIndex(slots, currentMins);
        var selectedSlot = slots[activeIdx];
        var selectedMins = root.timeToMinutes(selectedSlot.time);

        // Skip duplicate slots sharing the same minute timestamp so deltaTimer targets the next distinct change
        var nextIdx = (activeIdx + 1) % slots.length;
        for (var step = 1; step < slots.length; step++) {
            var candidateIdx = (activeIdx + step) % slots.length;
            if (root.timeToMinutes(slots[candidateIdx].time) !== selectedMins) {
                nextIdx = candidateIdx;
                break;
            }
        }

        var nextSlot = slots[nextIdx];
        var nextMins = root.timeToMinutes(nextSlot.time);
        var deltaMinutes;
        if (nextMins === selectedMins) {
            deltaMinutes = 1440;
        } else {
            deltaMinutes = (nextMins > currentMins) ? (nextMins - currentMins) : (1440 - currentMins + nextMins);
        }
        var deltaMs = (deltaMinutes * 60 - currentSecs) * 1000 - currentMillis;
        if (deltaMs <= 500) {
            deltaMs = 1000;
        }

        deltaTimer.stop();
        deltaTimer.interval = deltaMs;
        deltaTimer.start();

        root.logMessage("INFO", "Active slot: " + selectedSlot.time + " (" + (selectedSlot.label || "unlabeled") + "), next transition at: " + nextSlot.time + " in " + Math.round(deltaMs / 1000) + "s");

        root.currentSlot = selectedSlot;
        var revisionChanged = (root.appliedProfileRevision !== root.cfgProfileRevision);
        root.appliedProfileRevision = root.cfgProfileRevision;

        root.applyImage(selectedSlot.imagePath || "", animate, revisionChanged);
    }

    function checkClockSync() {
        if (!root.sortedSlots || root.sortedSlots.length === 0) {
            return;
        }

        var slots = root.sortedSlots;
        var now = new Date();
        var currentMins = now.getHours() * 60 + now.getMinutes();

        var activeIdx = root.findActiveSlotIndex(slots, currentMins);
        var expectedSlot = slots[activeIdx];
        var expectedPath = ProfileLogic.normalizePath(expectedSlot.imagePath || "");

        if (!root.currentSlot
                || root.currentSlot.time !== expectedSlot.time
                || (expectedPath !== root.currentImagePath && expectedPath !== root.pendingImagePath)) {
            root.logMessage("INFO", "Clock drift or wake detected. Resyncing slot to: " + expectedSlot.time);
            root.updateScheduledSlot(true);
        }
    }

    // Reactive Watchers (Profile/Revision only; visual props are declaratively bound)
    Connections {
        target: root.configuration
        ignoreUnknownSignals: true
        function onValueChanged(key, value) {
            if (key === "ActiveProfile" || key === "ProfileRevision") {
                if (root.isCompleted) {
                    root.scheduleReload();
                }
            }
        }
    }

    Component.onCompleted: {
        root.isCompleted = true;
        root.reloadProfile();
    }
}
