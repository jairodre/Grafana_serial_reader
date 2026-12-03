#!/usr/bin/env bash
# Safely restore the project-local data directory after a temporary external-HDD test.
# This script removes only the data symbolic link; it never removes files on the drive.
set -euo pipefail

# This script lives in app/tools/; the project folder is two levels up.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
DATA_LINK="$PROJECT_DIR/data"
SD_BACKUP="$PROJECT_DIR/data.sd-before-external"

die() {
    echo "ERROR: $*" >&2
    exit 1
}

[[ -L "$DATA_LINK" ]] || die "'$DATA_LINK' is not a symbolic link; nothing was changed."
[[ -d "$SD_BACKUP" ]] || die "Missing saved SD-card data directory: $SD_BACKUP"

if command -v docker >/dev/null 2>&1 && docker version >/dev/null 2>&1; then
    running_readers="$(docker ps --filter 'label=lab-dashboard.reader=true' --format '{{.Names}}')"
    [[ -z "$running_readers" ]] || die \
        "Serial reader containers are still running: $running_readers. Run './dashboard.sh stop' first."
fi

TARGET="$(readlink "$DATA_LINK")"

cat <<EOF
This will restore the original SD-card data directory:

  remove link only: $DATA_LINK -> $TARGET
  restore directory: $SD_BACKUP -> $DATA_LINK

Files under the external-drive target are not deleted or modified.
The external drive is not unmounted automatically.
EOF

read -r -p "Type RESTORE to continue: " answer
[[ "$answer" == "RESTORE" ]] || {
    echo "Cancelled."
    exit 0
}

# Flush pending writes before changing the project path. The dashboard must be stopped first.
sync
unlink "$DATA_LINK"
mv "$SD_BACKUP" "$DATA_LINK"

echo
echo "Restored project-local data directory: $DATA_LINK"
echo "External data remains at: $TARGET"
echo
echo "You may now unmount the external drive using its mount point, for example:"
echo "  sudo umount /media/\$USER/DRIVE_LABEL"
