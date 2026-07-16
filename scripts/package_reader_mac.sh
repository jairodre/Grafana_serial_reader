#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"
[[ "$(uname -s)" == "Darwin" ]] || { echo "Build the macOS binary on macOS."; exit 1; }
python3 -m venv .build-venv
.build-venv/bin/python -m pip install --upgrade pip
.build-venv/bin/python -m pip install --requirement reader/requirements-build.txt
.build-venv/bin/python -m PyInstaller --clean --onefile --name serial-reader-macos --distpath reader/bin reader/serial_reader.py
.build-venv/bin/python -m PyInstaller --clean --onefile --name reader-manager-macos --distpath reader/bin reader/reader_manager.py
echo "Built reader/bin/serial-reader-macos and reader/bin/reader-manager-macos"
