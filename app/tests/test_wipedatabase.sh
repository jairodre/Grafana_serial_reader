#!/usr/bin/env bash
set -euo pipefail

# Tests live in app/tests/; the project folder is two levels up.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lab-dashboard-wipedatabase.XXXXXX")"
trap 'rm -rf "$TEMP_DIR"' EXIT

cp -R "$PROJECT_DIR" "$TEMP_DIR/project"
mkdir -p "$TEMP_DIR/fake-bin"

cat > "$TEMP_DIR/fake-bin/docker" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$FAKE_DOCKER_LOG"
if [[ "${1:-}" == "volume" && "${2:-}" == "inspect" ]]; then
    exit 1
fi
exit 0
EOF
chmod +x "$TEMP_DIR/fake-bin/docker"

TEST_PROJECT="$TEMP_DIR/project"
cat > "$TEST_PROJECT/.env" <<'EOF'
INFLUX_IMAGE=influxdb:2.9.1
GRAFANA_IMAGE=grafana/grafana:12.4.0
INFLUX_USERNAME=admin
INFLUX_PASSWORD=old-password
INFLUX_ORG=lab
INFLUX_BUCKET=sensors
INFLUX_RETENTION=30d
INFLUX_TOKEN=old-token
GRAFANA_USER=admin
GRAFANA_PASSWORD=old-grafana-password
EOF
printf 'custom: reader configuration\n' > "$TEST_PROJECT/config/readers.yaml"
printf 'generated reader services\n' > "$TEST_PROJECT/app/runtime/generated.linux.yaml"
printf 'keep csv\n' > "$TEST_PROJECT/data/csv/preserved.csv"
printf 'keep root\n' > "$TEST_PROJECT/data/root/preserved.root"

printf 'WIPE DATABASE\n' |
    env \
        PATH="$TEMP_DIR/fake-bin:$PATH" \
        FAKE_DOCKER_LOG="$TEMP_DIR/docker.log" \
        "$TEST_PROJECT/dashboard.sh" wipedatabase \
        > "$TEMP_DIR/wipedatabase.log"

grep -qx 'custom: reader configuration' "$TEST_PROJECT/config/readers.yaml"
grep -qx 'keep csv' "$TEST_PROJECT/data/csv/preserved.csv"
grep -qx 'keep root' "$TEST_PROJECT/data/root/preserved.root"
grep -qx 'INFLUX_TOKEN=old-token' "$TEST_PROJECT/.env"
grep -qx 'GRAFANA_PASSWORD=old-grafana-password' "$TEST_PROJECT/.env"
grep -qx 'generated reader services' "$TEST_PROJECT/app/runtime/generated.linux.yaml"
grep -q 'compose .*down -v --remove-orphans' "$TEMP_DIR/docker.log"
grep -q 'Database/dashboard wipe complete.' "$TEMP_DIR/wipedatabase.log"

echo "wipedatabase preservation smoke test: PASS"
