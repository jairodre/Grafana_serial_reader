#!/usr/bin/env bash
set -euo pipefail

# Tests live in app/tests/; the project folder is two levels up.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lab-dashboard-freshinstall.XXXXXX")"
trap 'rm -rf "$TEMP_DIR"' EXIT

cp -R "$PROJECT_DIR" "$TEMP_DIR/project"
mkdir -p "$TEMP_DIR/fake-bin" "$TEMP_DIR/docker-state"

cat > "$TEMP_DIR/fake-bin/docker" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$FAKE_DOCKER_LOG"

if [[ "${1:-}" == "version" ]]; then
    exit 0
fi
if [[ "${1:-}" == "compose" && "${2:-}" == "version" ]]; then
    exit 0
fi
if [[ "${1:-}" == "compose" ]]; then
    exit 0
fi
if [[ "${1:-}" == "ps" ]]; then
    exit 0
fi
if [[ "${1:-}" == "rm" ]]; then
    exit 0
fi
if [[ "${1:-}" == "volume" && "${2:-}" == "inspect" ]]; then
    [[ -f "$FAKE_DOCKER_STATE/${3:-missing}" ]]
    exit
fi
if [[ "${1:-}" == "volume" && "${2:-}" == "rm" ]]; then
    rm -f "$FAKE_DOCKER_STATE/${3:-missing}"
    exit 0
fi
if [[ "${1:-}" == "network" || "${1:-}" == "image" ]]; then
    exit 0
fi
exit 0
EOF
chmod +x "$TEMP_DIR/fake-bin/docker"

TEST_PROJECT="$TEMP_DIR/project"
printf 'OLD_ENV=yes\n' > "$TEST_PROJECT/.env"
printf 'custom: configuration\n' > "$TEST_PROJECT/config/readers.yaml"
mkdir -p "$TEST_PROJECT/app/runtime/venv" "$TEST_PROJECT/app/runtime/logs"
printf 'generated\n' > "$TEST_PROJECT/app/runtime/generated.linux.yaml"
printf 'runtime\n' > "$TEST_PROJECT/app/runtime/venv/runtime"
printf 'log\n' > "$TEST_PROJECT/app/runtime/logs/reader-manager.log"
# Leftovers of the earlier layout are cleaned too.
mkdir -p "$TEST_PROJECT/.venv" "$TEST_PROJECT/logs"
printf 'old\n' > "$TEST_PROJECT/config/generated.linux.yaml"
printf 'keep csv\n' > "$TEST_PROJECT/data/csv/preserved.csv"
printf 'keep root\n' > "$TEST_PROJECT/data/root/preserved.root"

touch \
    "$TEMP_DIR/docker-state/lab-dashboard_influxdb-data" \
    "$TEMP_DIR/docker-state/lab-dashboard_influxdb-config" \
    "$TEMP_DIR/docker-state/lab-dashboard_grafana-data"

printf 'FRESH INSTALL\n' |
    env \
        PATH="$TEMP_DIR/fake-bin:$PATH" \
        FAKE_DOCKER_LOG="$TEMP_DIR/docker.log" \
        FAKE_DOCKER_STATE="$TEMP_DIR/docker-state" \
        "$TEST_PROJECT/dashboard.sh" freshinstall \
        > "$TEMP_DIR/freshinstall.log"

grep -qx 'INFLUX_RETENTION=30d' "$TEST_PROJECT/.env"
cmp "$TEST_PROJECT/examples/readers.starter.yaml" "$TEST_PROJECT/config/readers.yaml"
grep -qx 'keep csv' "$TEST_PROJECT/data/csv/preserved.csv"
grep -qx 'keep root' "$TEST_PROJECT/data/root/preserved.root"
[[ ! -e "$TEST_PROJECT/app/runtime/generated.linux.yaml" ]]
[[ ! -e "$TEST_PROJECT/app/runtime/venv" ]]
[[ ! -e "$TEST_PROJECT/app/runtime/logs/reader-manager.log" ]]
[[ -e "$TEST_PROJECT/app/runtime/.gitkeep" ]]
[[ ! -e "$TEST_PROJECT/config/generated.linux.yaml" ]]
[[ ! -e "$TEST_PROJECT/.venv" ]]
[[ ! -e "$TEST_PROJECT/logs" ]]
[[ ! -e "$TEMP_DIR/docker-state/lab-dashboard_influxdb-data" ]]
[[ ! -e "$TEMP_DIR/docker-state/lab-dashboard_influxdb-config" ]]
[[ ! -e "$TEMP_DIR/docker-state/lab-dashboard_grafana-data" ]]
grep -q 'compose .*down -v --remove-orphans' "$TEMP_DIR/docker.log"
grep -q 'Fresh installation state created.' "$TEMP_DIR/freshinstall.log"

echo "freshinstall preservation/wipe smoke test: PASS"
