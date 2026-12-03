#!/usr/bin/env bash
set -euo pipefail

# Tests live in app/tests/; the project folder is two levels up.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lab-dashboard-external-data.XXXXXX")"
trap 'rm -rf "$TEMP_DIR"' EXIT

cp "$PROJECT_DIR/app/tools/remove_external_data.sh" "$TEMP_DIR/remove_external_data.sh"
chmod +x "$TEMP_DIR/remove_external_data.sh"

mkdir -p "$TEMP_DIR/project/data.sd-before-external" "$TEMP_DIR/external/csv"
printf 'original SD data\n' > "$TEMP_DIR/project/data.sd-before-external/original.txt"
printf 'external test data\n' > "$TEMP_DIR/external/csv/test.csv"
ln -s "$TEMP_DIR/external" "$TEMP_DIR/project/data"

# The helper derives its project root from its own app/tools/ directory.
mkdir -p "$TEMP_DIR/project/app/tools"
mv "$TEMP_DIR/remove_external_data.sh" "$TEMP_DIR/project/app/tools/remove_external_data.sh"

printf 'RESTORE\n' | "$TEMP_DIR/project/app/tools/remove_external_data.sh" > "$TEMP_DIR/output.log"

[[ -d "$TEMP_DIR/project/data" ]]
[[ ! -L "$TEMP_DIR/project/data" ]]
grep -qx 'original SD data' "$TEMP_DIR/project/data/original.txt"
grep -qx 'external test data' "$TEMP_DIR/external/csv/test.csv"
grep -q 'Files under the external-drive target are not deleted' "$TEMP_DIR/output.log"

echo "external data restoration safety test: PASS"
