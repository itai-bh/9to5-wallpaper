#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PACKAGE_ID="org.kde.plasma.9to5"

echo "Installing KDE Plasma wallpaper extension: ${PACKAGE_ID} (9to5-wallpaper)"

# Remove the symlink left by the previous installer. Do not follow it.
USER_DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
USER_CACHE_HOME="${XDG_CACHE_HOME:-${HOME}/.cache}"
USER_PKG_ROOT="${USER_DATA_HOME}/plasma/wallpapers"
USER_PKG_DIR="${USER_PKG_ROOT}/${PACKAGE_ID}"
FIXED_LEGACY_LINK="${HOME}/.local/share/plasma/wallpapers/${PACKAGE_ID}"

for link_path in "${FIXED_LEGACY_LINK}" "${USER_PKG_DIR}"; do
    if [ -L "${link_path}" ]; then
        rm -- "${link_path}"
    fi
done

# Stage only package files so .git/, tests/, and build scripts are not installed
STAGE_DIR="$(mktemp -d)"
trap 'rm -rf -- "${STAGE_DIR}"' EXIT

cp "${SCRIPT_DIR}/metadata.json" "${STAGE_DIR}/"
cp -r "${SCRIPT_DIR}/contents" "${STAGE_DIR}/"
find "${STAGE_DIR}/contents" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
find "${STAGE_DIR}/contents" -type f -name "*.pyc" -delete 2>/dev/null || true

# Check if already installed in the writable user package root, upgrade or install cleanly via kpackagetool6
if kpackagetool6 --type Plasma/Wallpaper --packageroot "${USER_PKG_ROOT}" --show "${USER_PKG_DIR}" >/dev/null 2>&1; then
    echo "Upgrading existing package..."
    kpackagetool6 --type Plasma/Wallpaper -u "${STAGE_DIR}"
else
    echo "Installing package..."
    kpackagetool6 --type Plasma/Wallpaper -i "${STAGE_DIR}"
fi

# Clear only QML bytecode caches (avoid deleting live mmap'd KSharedDataCache plasma* files)
rm -rf "${USER_CACHE_HOME}"/qmlcache* "${USER_CACHE_HOME}/plasmashell/qmlcache" 2>/dev/null || true

echo "Installation complete!"
echo "To preview or apply:"
echo "  Right-click desktop -> 'Configure Desktop and Wallpaper...' -> Select '9to5 Wallpaper'"
