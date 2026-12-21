// Convert QML file:// URL to clean filesystem path
function urlToPath(url) {
    if (!url) return "";
    var str = String(url);
    if (str.indexOf("file://") === 0) {
        var withoutScheme = str.substring(7);
        try {
            return decodeURIComponent(withoutScheme);
        } catch (e) {
            return withoutScheme;
        }
    }
    return str;
}

// Convert a filesystem path (or file:// URL) into a properly percent-encoded file:// URL
function pathToFileUrl(path) {
    if (!path) return "";
    var clean = urlToPath(path);
    if (!clean) return "";
    var parts = clean.split("/");
    for (var i = 0; i < parts.length; i++) {
        parts[i] = encodeURIComponent(parts[i]);
    }
    var encoded = parts.join("/");
    if (encoded.indexOf("/") !== 0) {
        encoded = "/" + encoded;
    }
    return "file://" + encoded;
}

// Normalize a path or file:// URL for equality comparisons
function normalizePath(p) {
    if (!p) return "";
    var clean = urlToPath(p).replace(/\/+/g, "/");
    if (clean.length > 1) {
        clean = clean.replace(/\/+$/, "");
    }
    return clean;
}

// POSIX single-quote shell escaping
function shq(s) {
    return "'" + String(s).replace(/'/g, "'\\''") + "'";
}

// Check whether a path has a supported image file extension
function isSupportedImagePath(path) {
    if (!path) return false;
    var clean = urlToPath(path);
    return /\.(jpe?g|png|webp|avif|bmp|gif|tiff?|svg|heic|heif)$/i.test(clean);
}

// Convert "HH:mm" time string to minutes from midnight [0, 1439]
function parseTimeToMinutes(t) {
    if (!t) return 0;
    var p = String(t).split(":");
    var hh = parseInt(p[0], 10);
    var mm = p.length > 1 ? parseInt(p[1], 10) : 0;
    if (isNaN(hh)) hh = 0;
    if (isNaN(mm)) mm = 0;
    var total = (hh * 60 + mm) % 1440;
    if (total < 0) total += 1440;
    return total;
}

// Format minutes from midnight to "HH:mm" string
function formatMinutesToTime(totalMins) {
    var m = Math.round(totalMins) % 1440;
    if (m < 0) m += 1440;
    var hh = Math.floor(m / 60);
    var mm = m % 60;
    return (hh < 10 ? "0" + hh : "" + hh) + ":" + (mm < 10 ? "0" + mm : "" + mm);
}

// Compute evenly distributed "HH:mm" times across a 24-hour cycle
function computeEvenIntervals(count) {
    var result = [];
    if (count <= 0) return result;
    for (var i = 0; i < count; i++) {
        var totalMins = Math.round((i / count) * 1440) % 1440;
        result.push(formatMinutesToTime(totalMins));
    }
    return result;
}

// Returns preset slot arrays: [{ time, label }]
function getPresetSlots(presetType) {
    var times = [];
    if (presetType === "2stage") {
        times = [
            { time: "07:00", label: "Day" },
            { time: "19:00", label: "Night" }
        ];
    } else if (presetType === "4stage") {
        times = [
            { time: "06:00", label: "Dawn" },
            { time: "12:00", label: "Noon" },
            { time: "18:00", label: "Dusk" },
            { time: "22:00", label: "Night" }
        ];
    } else if (presetType === "8stage") {
        for (var h = 0; h < 24; h += 3) {
            times.push({
                time: (h < 10 ? "0" + h : "" + h) + ":00",
                label: ""
            });
        }
    } else if (presetType === "16stage") {
        for (var i = 0; i < 16; i++) {
            times.push({
                time: formatMinutesToTime((i / 16.0) * 1440),
                label: ""
            });
        }
    }
    return times;
}

// Sorts an array of slot objects chronologically by time
function sortSlots(slotsArray) {
    return slotsArray.slice().sort(function(a, b) {
        return parseTimeToMinutes(a.time) - parseTimeToMinutes(b.time);
    });
}

// Generates a sanitized profile ID from a name
function sanitizeProfileId(name) {
    var id = (name || "").toLowerCase().replace(/[^a-z0-9]/g, "-").replace(/-+/g, "-").replace(/^-|-$/g, "");
    return id || "custom-profile";
}
