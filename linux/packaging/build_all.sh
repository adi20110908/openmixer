#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bash "${SCRIPT_DIR}/build_deb.sh"
bash "${SCRIPT_DIR}/build_rpm.sh"
bash "${SCRIPT_DIR}/build_appimage.sh"
