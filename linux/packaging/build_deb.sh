#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LINUX_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VERSION="$(tr -d ' \r\n' < "${LINUX_DIR}/../VERSION")"
PKG_NAME="openmixer-potato"
ARCH="all"

BUILD_ROOT="${LINUX_DIR}/build/deb/${PKG_NAME}_${VERSION}_${ARCH}"
DIST_DIR="${LINUX_DIR}/dist"
OUT_DEB="${DIST_DIR}/${PKG_NAME}_${VERSION}_${ARCH}.deb"

rm -rf "${BUILD_ROOT}"
mkdir -p "${DIST_DIR}"
mkdir -p "${BUILD_ROOT}/DEBIAN"
mkdir -p "${BUILD_ROOT}/usr/bin"
mkdir -p "${BUILD_ROOT}/usr/share/${PKG_NAME}/src"
mkdir -p "${BUILD_ROOT}/usr/share/${PKG_NAME}/assets"
mkdir -p "${BUILD_ROOT}/usr/share/${PKG_NAME}/pipewire"
mkdir -p "${BUILD_ROOT}/usr/share/applications"
mkdir -p "${BUILD_ROOT}/usr/share/icons/hicolor/256x256/apps"
mkdir -p "${BUILD_ROOT}/usr/share/icons/hicolor/64x64/apps"

cp "${LINUX_DIR}/main.py" "${BUILD_ROOT}/usr/share/${PKG_NAME}/main.py"
cp "${LINUX_DIR}/src/"*.py "${BUILD_ROOT}/usr/share/${PKG_NAME}/src/"
cp "${LINUX_DIR}/assets/openmixer.png" "${BUILD_ROOT}/usr/share/${PKG_NAME}/assets/openmixer.png"
cp "${LINUX_DIR}/assets/openmixer-64.png" "${BUILD_ROOT}/usr/share/${PKG_NAME}/assets/openmixer-64.png"
cp "${SCRIPT_DIR}/99-openmixer-potato.conf" "${BUILD_ROOT}/usr/share/${PKG_NAME}/pipewire/99-openmixer-potato.conf"
cp "${SCRIPT_DIR}/openmixer-potato.desktop" "${BUILD_ROOT}/usr/share/applications/openmixer-potato.desktop"
cp "${LINUX_DIR}/assets/openmixer.png" "${BUILD_ROOT}/usr/share/icons/hicolor/256x256/apps/openmixer-potato.png"
cp "${LINUX_DIR}/assets/openmixer-64.png" "${BUILD_ROOT}/usr/share/icons/hicolor/64x64/apps/openmixer-potato.png"

cat > "${BUILD_ROOT}/usr/bin/${PKG_NAME}" << 'EOF'
#!/usr/bin/env bash
exec python3 /usr/share/openmixer-potato/main.py "$@"
EOF
chmod 0755 "${BUILD_ROOT}/usr/bin/${PKG_NAME}"

INSTALLED_KB="$(du -sk "${BUILD_ROOT}/usr" | awk '{print $1}')"

cat > "${BUILD_ROOT}/DEBIAN/control" << EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: sound
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_KB}
Depends: python3 (>= 3.9), python3-tk, python3-numpy, python3-psutil, libpulse0, pulseaudio-utils
Recommends: playerctl, pavucontrol, pipewire-bin
Maintainer: OpenMixer Contributors <noreply@github.com>
Homepage: https://github.com/adi20110908/openmixer
Description: OpenMixer Potato virtual audio mixer for Linux (PipeWire / PulseAudio)
 Native Voicemeeter Potato style virtual audio mixer console with 6 dedicated
 unidirectional virtual audio ports, live MPRIS2 media deck, per-app volume
 sliders, DSP FX (IntelliPan, EQ, Comp, Gate, Reverb, Delay), and VBAN UDP.
EOF

cat > "${BUILD_ROOT}/DEBIAN/postinst" << 'EOF'
#!/usr/bin/env bash
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 0755 "${BUILD_ROOT}/DEBIAN/postinst"

cat > "${BUILD_ROOT}/DEBIAN/postrm" << 'EOF'
#!/usr/bin/env bash
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 0755 "${BUILD_ROOT}/DEBIAN/postrm"

dpkg-deb --build --root-owner-group "${BUILD_ROOT}" "${OUT_DEB}"
echo "DEB_BUILT: ${OUT_DEB} ($(stat -c%s "${OUT_DEB}") bytes)"
