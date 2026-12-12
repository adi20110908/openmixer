#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LINUX_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VERSION="$(tr -d ' \r\n' < "${LINUX_DIR}/../VERSION")"
PKG_NAME="openmixer-potato"

RPM_TOP="${LINUX_DIR}/build/rpm"
DIST_DIR="${LINUX_DIR}/dist"
OUT_RPM="${DIST_DIR}/${PKG_NAME}-${VERSION}-1.noarch.rpm"

rm -rf "${RPM_TOP}"
mkdir -p "${DIST_DIR}"
mkdir -p "${RPM_TOP}/"{BUILD,RPMS,SOURCES,SPECS,SRPMS}

rpmbuild -bb \
    --define "_topdir ${RPM_TOP}" \
    --define "pkg_version ${VERSION}" \
    --define "src_linux ${LINUX_DIR}" \
    --define "_rpmdir ${RPM_TOP}/RPMS" \
    --define "dist_tag %{nil}" \
    "${SCRIPT_DIR}/openmixer-potato.spec"

BUILT_RPM="$(find "${RPM_TOP}/RPMS" -name "${PKG_NAME}-${VERSION}-*.rpm" | head -n 1)"
if [ -z "${BUILT_RPM}" ] || [ ! -f "${BUILT_RPM}" ]; then
    echo "ERROR: RPM was not generated!" >&2
    exit 1
fi
cp "${BUILT_RPM}" "${OUT_RPM}"
echo "RPM_BUILT: ${OUT_RPM} ($(stat -c%s "${OUT_RPM}") bytes)"
