#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LINUX_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VERSION="$(tr -d ' \r\n' < "${LINUX_DIR}/../VERSION")"
PKG_NAME="openmixer-potato"

BUILD_ROOT="${LINUX_DIR}/build/appimage"
DIST_DIR="${LINUX_DIR}/dist"
APPDIR="${BUILD_ROOT}/AppDir"
OUT_APPIMAGE="${DIST_DIR}/OpenMixer-Potato-${VERSION}-x86_64.AppImage"
VENV_DIR="${BUILD_ROOT}/venv"
TOOL_CACHE="${BUILD_ROOT}/tools/appimagetool-x86_64.AppImage"

rm -rf "${APPDIR}"
mkdir -p "${DIST_DIR}" "${BUILD_ROOT}/tools" "${BUILD_ROOT}/pyi_work" "${BUILD_ROOT}/pyi_dist"

# Create isolated venv with system-site-packages so system tkinter + numpy + psutil work with PyInstaller
if [ ! -d "${VENV_DIR}" ]; then
    python3 -m venv --system-site-packages "${VENV_DIR}"
fi
"${VENV_DIR}/bin/python" -m pip install --quiet --upgrade pip
if ! "${VENV_DIR}/bin/python" -m PyInstaller --version >/dev/null 2>&1; then
    "${VENV_DIR}/bin/python" -m pip install --quiet pyinstaller
fi

"${VENV_DIR}/bin/python" -m PyInstaller \
    --noconfirm --clean --onedir \
    --name "${PKG_NAME}" \
    --distpath "${BUILD_ROOT}/pyi_dist" \
    --workpath "${BUILD_ROOT}/pyi_work" \
    --specpath "${BUILD_ROOT}" \
    --paths "${LINUX_DIR}/src" \
    --add-data "${LINUX_DIR}/assets:assets" \
    --hidden-import "version" \
    --hidden-import "state_manager" \
    --hidden-import "virtual_ports" \
    --hidden-import "audio_engine" \
    --hidden-import "app_sessions" \
    --hidden-import "media_controller" \
    --hidden-import "sys_monitor" \
    --hidden-import "widgets" \
    --hidden-import "desktop_gui" \
    --hidden-import "psutil" \
    --hidden-import "numpy" \
    --hidden-import "tkinter" \
    "${LINUX_DIR}/main.py"

mkdir -p "${APPDIR}/usr/lib/${PKG_NAME}"
mkdir -p "${APPDIR}/usr/share/${PKG_NAME}/pipewire"
mkdir -p "${APPDIR}/usr/share/applications"
mkdir -p "${APPDIR}/usr/share/icons/hicolor/256x256/apps"
mkdir -p "${APPDIR}/usr/share/icons/hicolor/64x64/apps"

cp -a "${BUILD_ROOT}/pyi_dist/${PKG_NAME}/." "${APPDIR}/usr/lib/${PKG_NAME}/"
cp "${SCRIPT_DIR}/99-openmixer-potato.conf" "${APPDIR}/usr/share/${PKG_NAME}/pipewire/99-openmixer-potato.conf"
cp "${SCRIPT_DIR}/openmixer-potato.desktop" "${APPDIR}/openmixer-potato.desktop"
cp "${SCRIPT_DIR}/openmixer-potato.desktop" "${APPDIR}/usr/share/applications/openmixer-potato.desktop"
cp "${LINUX_DIR}/assets/openmixer.png" "${APPDIR}/openmixer-potato.png"
cp "${LINUX_DIR}/assets/openmixer.png" "${APPDIR}/usr/share/icons/hicolor/256x256/apps/openmixer-potato.png"
cp "${LINUX_DIR}/assets/openmixer-64.png" "${APPDIR}/usr/share/icons/hicolor/64x64/apps/openmixer-potato.png"

cat > "${APPDIR}/AppRun" << 'EOF'
#!/usr/bin/env bash
HERE="$(dirname "$(readlink -f "${0}")")"
exec "${HERE}/usr/lib/openmixer-potato/openmixer-potato" "$@"
EOF
chmod 0755 "${APPDIR}/AppRun"

if [ ! -f "${TOOL_CACHE}" ]; then
    TOOL_URL="https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
    curl -fL --retry 3 -o "${TOOL_CACHE}" "${TOOL_URL}"
    chmod 0755 "${TOOL_CACHE}"
fi

ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "${TOOL_CACHE}" "${APPDIR}" "${OUT_APPIMAGE}"
chmod 0755 "${OUT_APPIMAGE}"
APPIMAGE_EXTRACT_AND_RUN=1 "${OUT_APPIMAGE}" --self-test
echo "APPIMAGE_BUILT: ${OUT_APPIMAGE} ($(stat -c%s "${OUT_APPIMAGE}") bytes)"
