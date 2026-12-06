#!/usr/bin/env bash
# Build standalone macOS reader programs into app/reader/bin (optional; Python is
# otherwise used). Build files go to app/runtime/, which the launcher manages.
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
READER_DIR="$PROJECT_DIR/app/reader"
BUILD_DIR="$PROJECT_DIR/app/runtime/build"
[[ "$(uname -s)" == "Darwin" ]] || { echo "Build the macOS binary on macOS."; exit 1; }
mkdir -p "$BUILD_DIR"
python3 -m venv "$BUILD_DIR/venv"
"$BUILD_DIR/venv/bin/python" -m pip install --upgrade pip
"$BUILD_DIR/venv/bin/python" -m pip install --requirement "$READER_DIR/requirements-build.txt"
for name in reader:reader-macos reader_manager:reader-manager-macos; do
    "$BUILD_DIR/venv/bin/python" -m PyInstaller --clean --onefile --name "${name#*:}" \
        --distpath "$READER_DIR/bin" --workpath "$BUILD_DIR/work" --specpath "$BUILD_DIR" \
        --paths "$READER_DIR" --hidden-import pm1xx --hidden-import actions --hidden-import slots --collect-data tzdata --hidden-import pyvisa_py \
        --collect-submodules pyvisa_py --collect-all libusb_package \
        "$READER_DIR/${name%%:*}.py"
done
echo "Built app/reader/bin/reader-macos and app/reader/bin/reader-manager-macos"
