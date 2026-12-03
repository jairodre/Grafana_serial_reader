#!/usr/bin/env bash
# Temporarily redirect project-local CSV/ROOT files to a mounted external drive.
set -euo pipefail

# This script lives in app/tools/; the project folder is two levels up.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
DATA_PATH="$PROJECT_DIR/data"
SD_BACKUP="$PROJECT_DIR/data.sd-before-external"

die() {
    echo "ERROR: $*" >&2
    exit 1
}

usage() {
    cat <<EOF
Usage:
  $0 /path/to/mounted/external-drive

Example on Raspberry Pi OS:
  $0 "/media/\$USER/MY_DRIVE"
EOF
}

[[ $# -eq 1 ]] || {
    usage
    exit 1
}

DRIVE_PATH="$1"
[[ -d "$DRIVE_PATH" ]] || die "Drive path does not exist or is not mounted: $DRIVE_PATH"
DRIVE_PATH="$(cd "$DRIVE_PATH" && pwd -P)"
[[ "$DRIVE_PATH" != "$PROJECT_DIR" ]] || die "The external-drive path must not be the project directory."
[[ -d "$DATA_PATH" && ! -L "$DATA_PATH" ]] || \
    die "'$DATA_PATH' must be the current project-local directory; nothing was changed."
[[ ! -e "$SD_BACKUP" && ! -L "$SD_BACKUP" ]] || \
    die "'$SD_BACKUP' already exists. Restore or inspect the previous external-drive setup first."

if command -v docker >/dev/null 2>&1 && docker version >/dev/null 2>&1; then
    running_readers="$(docker ps --filter 'label=lab-dashboard.reader=true' --format '{{.Names}}')"
    [[ -z "$running_readers" ]] || die \
        "Serial reader containers are still running: $running_readers. Run './dashboard.sh stop' first."
fi

TARGET="$DRIVE_PATH/lab-dashboard-test-data"

cat <<EOF
This will direct new CSV/ROOT files to the external drive:

  save existing SD-card directory: $DATA_PATH -> $SD_BACKUP
  external target:                $TARGET

InfluxDB, Grafana, Docker volumes, and the project code remain on the SD card.
EOF

read -r -p "Type EXTERNAL to continue: " answer
[[ "$answer" == "EXTERNAL" ]] || {
    echo "Cancelled."
    exit 0
}

mkdir -p "$TARGET"
mv "$DATA_PATH" "$SD_BACKUP"
ln -s "$TARGET" "$DATA_PATH"
mkdir -p "$DATA_PATH/csv" "$DATA_PATH/root"

echo
echo "External data storage is active."
ls -ld "$DATA_PATH"
df -h "$DATA_PATH"
echo
echo "Start acquisition normally:"
echo "  ./dashboard.sh start"
echo
echo "When finished, stop the dashboard and restore local storage with:"
echo "  ./app/tools/remove_external_data.sh"
