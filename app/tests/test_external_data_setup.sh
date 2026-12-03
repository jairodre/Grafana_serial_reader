#!/usr/bin/env bash
set -euo pipefail

# Tests live in app/tests/; the project folder is two levels up.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lab-dashboard-external-data-setup.XXXXXX")"
trap 'rm -rf "$TEMP_DIR"' EXIT

mkdir -p "$TEMP_DIR/project/app/tools" "$TEMP_DIR/project/data/csv" "$TEMP_DIR/external-drive"
cp "$PROJECT_DIR/app/tools/use_external_data.sh" "$TEMP_DIR/project/app/tools/use_external_data.sh"
chmod +x "$TEMP_DIR/project/app/tools/use_external_data.sh"
printf 'local data\n' > "$TEMP_DIR/project/data/csv/original.csv"

printf 'EXTERNAL\n' |
    "$TEMP_DIR/project/app/tools/use_external_data.sh" "$TEMP_DIR/external-drive" \
    > "$TEMP_DIR/output.log"

[[ -L "$TEMP_DIR/project/data" ]]
[[ -d "$TEMP_DIR/project/data.sd-before-external" ]]
grep -qx 'local data' "$TEMP_DIR/project/data.sd-before-external/csv/original.csv"
[[ -d "$TEMP_DIR/external-drive/lab-dashboard-test-data/csv" ]]
[[ -d "$TEMP_DIR/external-drive/lab-dashboard-test-data/root" ]]
grep -q 'External data storage is active.' "$TEMP_DIR/output.log"

echo "external data setup safety test: PASS"
