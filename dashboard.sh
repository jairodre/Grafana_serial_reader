#!/usr/bin/env bash
set -euo pipefail

# Project layout:
#   dashboard.sh / dashboard.ps1   launchers (this file)
#   config/readers.yaml            the one file users edit
#   examples/                      copy-from examples; readers.starter.yaml is the reset template
#   data/                          CSV/ROOT output
#   app/                           code, Compose, Grafana files, tools, tests
#   app/runtime/                   everything the launcher creates (venv, logs, PID, generated files)
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$PROJECT_DIR/app"
RUNTIME_DIR="$APP_DIR/runtime"
READER_DIR="$APP_DIR/reader"
ENV_FILE="$PROJECT_DIR/.env"
ENV_TEMPLATE="$PROJECT_DIR/examples/env.example"
BASE_COMPOSE="$APP_DIR/compose.yaml"
GENERATED_COMPOSE="$RUNTIME_DIR/generated.linux.yaml"
READERS_CONFIG="$PROJECT_DIR/config/readers.yaml"
READERS_TEMPLATE="$PROJECT_DIR/examples/readers.starter.yaml"
DASHBOARD_DIR="$APP_DIR/grafana/dashboards"
PID_FILE="$RUNTIME_DIR/reader.pid"
MANAGER_LOG="$RUNTIME_DIR/logs/reader-manager.log"
VENV_DIR="$RUNTIME_DIR/venv"
READER_IMAGE="lab-dashboard-reader:local"
OS="$(uname -s)"
cd "$PROJECT_DIR"
mkdir -p "$RUNTIME_DIR/logs"

die() { echo "ERROR: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

random_hex() {
    if have openssl; then openssl rand -hex "$1"; else od -An -N "$1" -tx1 /dev/urandom | tr -d ' \n'; fi
}

volume_exists() { docker volume inspect lab-dashboard_influxdb-data >/dev/null 2>&1; }

init_env() {
    if [[ -s "$ENV_FILE" ]]; then chmod 600 "$ENV_FILE" 2>/dev/null || true; return; fi
    if have docker && volume_exists; then
        die "InfluxDB data exists but .env is missing. Restore .env; if it cannot be recovered, use '$0 freshinstall' after backing up readers.yaml and local data."
    fi
    cat > "$ENV_FILE" <<EOF
INFLUX_IMAGE=influxdb:2.9.1
GRAFANA_IMAGE=grafana/grafana:12.4.0
INFLUX_USERNAME=admin
INFLUX_PASSWORD=$(random_hex 18)
INFLUX_ORG=lab
INFLUX_BUCKET=sensors
INFLUX_RETENTION=30d
INFLUX_TOKEN=$(random_hex 32)
GRAFANA_USER=admin
GRAFANA_PASSWORD=$(random_hex 18)
EOF
    chmod 600 "$ENV_FILE"
    echo "Created .env with unique InfluxDB/Grafana credentials."
    echo "Reader ports and file formats are configured separately in config/readers.yaml."
}

load_env() {
    init_env
    if ! grep -q '^INFLUX_RETENTION=' "$ENV_FILE"; then
        printf '\nINFLUX_RETENTION=30d\n' >> "$ENV_FILE"
        chmod 600 "$ENV_FILE" 2>/dev/null || true
        echo "Added default INFLUX_RETENTION=30d to the existing .env."
        if have docker && docker version >/dev/null 2>&1 && volume_exists; then
            echo "NOTE: existing bucket retention was not changed; update it in the InfluxDB Buckets UI."
        fi
    fi
    if grep -qx 'GRAFANA_IMAGE=grafana/grafana:12' "$ENV_FILE"; then
        local migrated="$ENV_FILE.migrated"
        awk '{
            if ($0 == "GRAFANA_IMAGE=grafana/grafana:12") {
                print "GRAFANA_IMAGE=grafana/grafana:12.4.0"
            } else {
                print
            }
        }' "$ENV_FILE" > "$migrated"
        mv "$migrated" "$ENV_FILE"
        chmod 600 "$ENV_FILE" 2>/dev/null || true
        echo "Updated obsolete Grafana image tag to grafana/grafana:12.4.0."
    fi
    local line key value
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        [[ -z "$line" || "$line" == \#* ]] && continue
        [[ "$line" == *=* ]] || die "Invalid .env line (expected NAME=value): $line"
        key="${line%%=*}"
        value="${line#*=}"
        [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || die "Invalid .env variable name: $key"
        export "$key=$value"
    done < "$ENV_FILE"
    local required
    for required in INFLUX_IMAGE GRAFANA_IMAGE INFLUX_USERNAME INFLUX_PASSWORD INFLUX_ORG INFLUX_BUCKET INFLUX_RETENTION INFLUX_TOKEN GRAFANA_USER GRAFANA_PASSWORD; do
        [[ -n "${!required:-}" ]] || die "Missing $required in $ENV_FILE"
    done
    [[ "$INFLUX_IMAGE" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*:[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || \
        die "Invalid INFLUX_IMAGE in .env: $INFLUX_IMAGE"
    [[ "$GRAFANA_IMAGE" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*:[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || \
        die "Invalid GRAFANA_IMAGE in .env: $GRAFANA_IMAGE"
    [[ "$INFLUX_RETENTION" =~ ^[0-9]+(ns|us|ms|s|m|h|d|w)$ ]] || \
        die "Invalid INFLUX_RETENTION in .env: $INFLUX_RETENTION (examples: 30d, 52w, 0s)"
}

require_docker() {
    have docker || die "Docker is not installed. Follow the README installation section."
    docker version >/dev/null 2>&1 || die "Docker is installed but the daemon/Desktop is not running."
    docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is not available."
}

compose_base() { docker compose --env-file "$ENV_FILE" -f "$BASE_COMPOSE" "$@"; }
compose_linux() { docker compose --env-file "$ENV_FILE" -f "$BASE_COMPOSE" -f "$GENERATED_COMPOSE" "$@"; }

build_reader_image() {
    require_docker
    docker build --tag "$READER_IMAGE" "$READER_DIR"
}

host_ports() {
    local ports=()
    shopt -s nullglob
    if [[ "$OS" == "Darwin" ]]; then
        ports=(/dev/cu.usbmodem* /dev/cu.usbserial* /dev/cu.SLAB_USBtoUART*)
    else
        ports=(/dev/ttyACM* /dev/ttyUSB* /dev/ttyAMA* /dev/serial/by-id/*)
    fi
    shopt -u nullglob
    printf '%s\n' "${ports[@]}"
}

prepare_host_python() {
    if [[ -x "$READER_DIR/bin/reader-manager-macos" && -x "$READER_DIR/bin/reader-macos" ]]; then return; fi
    have python3 || die "Python 3.10+ is required unless packaged macOS readers are in app/reader/bin."
    [[ -d "$VENV_DIR" ]] || python3 -m venv "$VENV_DIR"
    "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --requirement "$READER_DIR/requirements.txt"
}

manager_command() {
    if [[ -x "$READER_DIR/bin/reader-manager-macos" && -x "$READER_DIR/bin/reader-macos" ]]; then
        printf '%s\n' "$READER_DIR/bin/reader-manager-macos"
    else
        printf '%s\n' "$VENV_DIR/bin/python" "$READER_DIR/reader_manager.py"
    fi
}

configure_readers() {
    local port_args=() port
    while IFS= read -r port; do [[ -n "$port" ]] && port_args+=(--port "$port"); done < <(host_ports)
    if [[ "$OS" == "Linux" ]]; then
        build_reader_image
        docker run --rm -it --user "$(id -u):$(id -g)" -v "$PROJECT_DIR:/project" -w /project "$READER_IMAGE" \
            python /app/reader_manager.py --config /project/config/readers.yaml --project-root /project --configure "${port_args[@]}"
    elif [[ "$OS" == "Darwin" ]]; then
        prepare_host_python
        local manager=(); while IFS= read -r line; do manager+=("$line"); done < <(manager_command)
        "${manager[@]}" --config "$READERS_CONFIG" --project-root "$PROJECT_DIR" --configure "${port_args[@]}"
    else
        die "Use dashboard.ps1 on Windows."
    fi
}

generate_linux_compose() {
    build_reader_image
    docker run --rm -v "$PROJECT_DIR:/project:ro" -w /project "$READER_IMAGE" \
        python /app/reader_manager.py --config /project/config/readers.yaml --project-root /project --print-compose \
        > "$GENERATED_COMPOSE"
    local ports=()
    while IFS= read -r port; do [[ -n "$port" ]] && ports+=("$port"); done < <(
        docker run --rm -v "$PROJECT_DIR:/project:ro" -w /project "$READER_IMAGE" \
            python /app/reader_manager.py --config /project/config/readers.yaml --project-root /project --print-ports
    )
    local port
    for port in "${ports[@]}"; do
        [[ -e "$port" ]] || die "Configured serial port does not exist: $port. Run '$0 configure'."
        [[ -r "$port" && -w "$port" ]] || die "No read/write access to $port. Add your user to dialout and log in again."
    done
    # Power-meter readers use USB, not a serial port: warn if no Thorlabs device
    # (USB vendor 1313) is plugged in. The reader itself keeps retrying.
    local meters
    meters="$(docker run --rm -v "$PROJECT_DIR:/project:ro" -w /project "$READER_IMAGE" \
        python /app/reader_manager.py --config /project/config/readers.yaml --project-root /project --print-meters)"
    if [[ -n "$meters" ]] && ! grep -qsix '1313' /sys/bus/usb/devices/*/idVendor; then
        echo "WARNING: a power-meter reader is enabled but no Thorlabs USB device is connected;"
        echo "         the reader starts anyway and keeps retrying until the meter is plugged in."
    fi
    # The overlay's ../data and ../config paths are relative to app/ (the folder of
    # the first Compose file). Refuse to start if Compose resolved them inside app/.
    if compose_linux config 2>/dev/null | grep -Fq "source: $APP_DIR/data"; then
        die "Docker Compose resolved the reader data folder to $APP_DIR/data instead of $PROJECT_DIR/data; nothing was started."
    fi
}

# Rebuild the Grafana dashboards from readers.yaml: one dashboard per reader
# `dashboard:` name, one graph + latest values per sensor or shared sensor title.
# Generated dashboards no reader uses any more are removed. Grafana reloads the
# files within ~30 seconds. A failure only warns, so services and readers still start.
update_dashboard() {
    (
        if [[ "$OS" == "Linux" ]]; then
            build_reader_image >/dev/null
            docker run --rm --user "$(id -u):$(id -g)" -v "$PROJECT_DIR:/project" -w /project "$READER_IMAGE" \
                python /app/reader_manager.py --config /project/config/readers.yaml --project-root /project \
                --write-dashboards /project/app/grafana/dashboards
        else
            prepare_host_python >/dev/null
            local manager=(); while IFS= read -r line; do manager+=("$line"); done < <(manager_command)
            "${manager[@]}" --config "$READERS_CONFIG" --project-root "$PROJECT_DIR" \
                --write-dashboards "$DASHBOARD_DIR"
        fi
    ) || echo "WARNING: Grafana dashboards were not updated from readers.yaml; the previous ones are kept."
}

wait_influx() {
    echo "Waiting for InfluxDB..."
    local i
    for i in {1..90}; do
        if have curl && curl -fsS http://localhost:8086/health >/dev/null 2>&1; then echo "InfluxDB is ready."; return; fi
        sleep 1
    done
    compose_base logs --tail=100 influxdb
    die "InfluxDB did not become healthy."
}

manager_running() { [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; }

start_host_manager() {
    prepare_host_python
    if manager_running; then echo "Reader manager already runs as PID $(cat "$PID_FILE")."; return; fi
    local manager=(); while IFS= read -r line; do manager+=("$line"); done < <(manager_command)
    export INFLUX_URL=http://localhost:8086
    export PYTHONUNBUFFERED=1
    nohup "${manager[@]}" --config "$READERS_CONFIG" --project-root "$PROJECT_DIR" --check-ports --run >"$MANAGER_LOG" 2>&1 &
    echo $! > "$PID_FILE"
    sleep 1
    manager_running || { tail -n 100 "$MANAGER_LOG" || true; die "Reader manager failed to start."; }
    echo "Reader manager started as PID $(cat "$PID_FILE")."
}

stop_host_manager() {
    if manager_running; then
        local pid; pid="$(cat "$PID_FILE")"; kill "$pid" 2>/dev/null || true
        local i; for i in {1..44}; do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
        kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
}

start_all() {
    require_docker; load_env
    update_dashboard
    if [[ "$OS" == "Linux" ]]; then
        generate_linux_compose
        compose_linux config >/dev/null
        compose_linux up -d --remove-orphans
    elif [[ "$OS" == "Darwin" ]]; then
        compose_base config >/dev/null
        compose_base up -d --remove-orphans
        wait_influx
        start_host_manager
    else die "Use dashboard.ps1 on Windows."; fi
    echo "Grafana:  http://localhost:3000"
    echo "InfluxDB: http://localhost:8086"
    echo "Run '$0 status' to see every reader instance."
}

stop_all() {
    load_env
    if [[ "$OS" == "Linux" && -s "$GENERATED_COMPOSE" ]]; then compose_linux down --remove-orphans
    elif [[ "$OS" == "Darwin" ]]; then stop_host_manager; compose_base down --remove-orphans
    else compose_base down --remove-orphans; fi
}

start_services() {
    require_docker; load_env
    update_dashboard
    compose_base config >/dev/null
    compose_base up -d influxdb grafana
    wait_influx
    echo "Database services are running; this command did not start any serial readers."
    echo "Grafana:  http://localhost:3000"
    echo "InfluxDB: http://localhost:8086"
}

apply_retention() {
    require_docker; load_env
    docker inspect -f '{{.State.Running}}' lab-influxdb 2>/dev/null | grep -qx true || \
        die "InfluxDB is not running. Run '$0 startservices' or '$0 start' first."
    wait_influx
    local bucket_id
    bucket_id="$(
        docker exec lab-influxdb influx bucket list \
            --host http://localhost:8086 \
            --org "$INFLUX_ORG" \
            --token "$INFLUX_TOKEN" \
            --name "$INFLUX_BUCKET" \
            --hide-headers | awk 'NR == 1 {print $1}'
    )"
    [[ -n "$bucket_id" ]] || die "Could not find bucket '$INFLUX_BUCKET' in org '$INFLUX_ORG'."
    docker exec lab-influxdb influx bucket update \
        --host http://localhost:8086 \
        --org "$INFLUX_ORG" \
        --token "$INFLUX_TOKEN" \
        --id "$bucket_id" \
        --retention "$INFLUX_RETENTION"
    echo "Applied retention $INFLUX_RETENTION to bucket $INFLUX_BUCKET."
}

validate_readers() {
    if [[ "$OS" == "Linux" ]]; then
        build_reader_image
        docker run --rm -v "$PROJECT_DIR:/project:ro" -w /project "$READER_IMAGE" \
            python /app/reader_manager.py --config /project/config/readers.yaml --project-root /project --validate
    else
        prepare_host_python
        local manager=(); while IFS= read -r line; do manager+=("$line"); done < <(manager_command)
        "${manager[@]}" --config "$READERS_CONFIG" --project-root "$PROJECT_DIR" --validate
    fi
}

reset_readers() {
    load_env
    update_dashboard
    if [[ "$OS" == "Linux" ]]; then
        generate_linux_compose
        local services=()
        while IFS= read -r service; do [[ "$service" == serial-reader-* ]] && services+=("$service"); done < <(compose_linux config --services)
        compose_linux up -d --force-recreate "${services[@]}"
    else
        stop_host_manager; start_host_manager
    fi
}

status() {
    load_env
    if [[ "$OS" == "Linux" && -s "$GENERATED_COMPOSE" ]]; then compose_linux ps
    else compose_base ps; manager_running && echo "reader-manager: running PID $(cat "$PID_FILE")" || echo "reader-manager: stopped"; fi
}

reader_logs() {
    load_env
    if [[ "$OS" == "Linux" && -s "$GENERATED_COMPOSE" ]]; then
        local services=(); while IFS= read -r service; do [[ "$service" == serial-reader-* ]] && services+=("$service"); done < <(compose_linux config --services)
        compose_linux logs -f --tail=100 "${services[@]}"
    else touch "$MANAGER_LOG"; tail -F "$MANAGER_LOG"; fi
}

all_logs() { load_env; if [[ "$OS" == "Linux" && -s "$GENERATED_COMPOSE" ]]; then compose_linux logs -f --tail=100; else compose_base logs -f --tail=100; fi; }

credentials() {
    load_env
    cat <<EOF
Grafana:  http://localhost:3000  user=$GRAFANA_USER  password=$GRAFANA_PASSWORD
InfluxDB: http://localhost:8086  user=$INFLUX_USERNAME  password=$INFLUX_PASSWORD
Org=$INFLUX_ORG  Default bucket=$INFLUX_BUCKET  Initial retention=$INFLUX_RETENTION
Token location: $ENV_FILE (INFLUX_TOKEN); Grafana receives it automatically.
Reader configuration: $READERS_CONFIG
EOF
    action_secrets_status
}

# Names given by password_env:/url_env: in readers.yaml (guard actions).
action_secret_names() {
    [[ -f "$READERS_CONFIG" ]] || return 0
    grep -v '^[[:space:]]*#' "$READERS_CONFIG" \
        | grep -oE '(password_env|url_env):[[:space:]]*["'"'"']?[A-Za-z_][A-Za-z0-9_]*' \
        | sed -E 's/^[a-z_]+:[[:space:]]*["'"'"']?//' | sort -u
}

action_secrets_status() {
    local names; names="$(action_secret_names)"
    [[ -n "$names" ]] || return 0
    echo "Action secrets in .env (values not shown):"
    local name
    for name in $names; do
        if grep -q "^$name=." "$ENV_FILE"; then echo "  $name: set"
        else echo "  $name: NOT SET (run '$0 secret $name')"; fi
    done
}

RESERVED_ENV_NAMES="INFLUX_IMAGE GRAFANA_IMAGE INFLUX_USERNAME INFLUX_PASSWORD INFLUX_ORG INFLUX_BUCKET INFLUX_RETENTION INFLUX_TOKEN INFLUX_URL GRAFANA_USER GRAFANA_PASSWORD"

# Store a password or URL for a guard action in .env without showing it.
set_secret() {
    local name="${1:-}"
    [[ "$name" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || \
        die "Usage: $0 secret NAME   (the name given in password_env: or url_env:, such as PDU_PASSWORD)"
    local reserved
    for reserved in $RESERVED_ENV_NAMES; do
        [[ "$name" == "$reserved" ]] && die "$name is managed by the launcher; choose another name."
    done
    init_env
    local value="" again=""
    if [[ -t 0 ]]; then
        read -rs -p "Value for $name (not shown): " value; echo
        read -rs -p "Again: " again; echo
        [[ "$value" == "$again" ]] || die "The two entries differ; nothing was changed."
    else
        IFS= read -r value || true   # piped, e.g. from a password manager
    fi
    [[ -n "$value" ]] || die "Empty value; nothing was changed."
    local line="$name=$value" special=$' \t$"#\\`'
    if [[ "$value" == *"'"* ]]; then
        [[ "$value" == "'"* || "$value" == *["$special"]* ]] && \
            die "This value mixes ' with spaces or \$ \" # \\ \` characters, which .env cannot store safely; nothing was changed."
    elif [[ "$value" == *["$special"]* ]]; then
        line="$name='$value'"   # single quotes: Docker Compose takes the value literally
    fi
    local temporary="$ENV_FILE.tmp.$$"
    ( umask 077; grep -v "^$name=" "$ENV_FILE" > "$temporary" || true; printf '%s\n' "$line" >> "$temporary" )
    mv "$temporary" "$ENV_FILE"
    chmod 600 "$ENV_FILE" 2>/dev/null || true
    echo "Saved $name in .env. Check it with '$0 selftest', then apply it with '$0 resetscripts'."
}

self_test() {
    load_env
    if [[ "$OS" == "Linux" ]]; then
        build_reader_image
        docker run --rm --user "$(id -u):$(id -g)" -v "$PROJECT_DIR:/project" -w /project "$READER_IMAGE" \
            python /app/reader_manager.py --config /project/config/readers.yaml --project-root /project --self-test
    else
        prepare_host_python
        local manager=(); while IFS= read -r line; do manager+=("$line"); done < <(manager_command)
        "${manager[@]}" --config "$READERS_CONFIG" --project-root "$PROJECT_DIR" --self-test
    fi
}

# Outlet states (read from the devices; nothing is switched) and each guard's state.
show_guards() {
    if [[ "$OS" == "Linux" ]]; then
        build_reader_image >/dev/null 2>&1 || build_reader_image >/dev/null   # quiet unless it fails
        docker run --rm -v "$PROJECT_DIR:/project:ro" -w /project "$READER_IMAGE" \
            python /app/reader_manager.py --config /project/config/readers.yaml --project-root /project --guards
    else
        prepare_host_python >/dev/null
        local manager=(); while IFS= read -r line; do manager+=("$line"); done < <(manager_command)
        "${manager[@]}" --config "$READERS_CONFIG" --project-root "$PROJECT_DIR" --guards
    fi
}

wipe_database() {
    cat <<EOF
WARNING: wipedatabase deletes only Docker-managed dashboard/database state:
  - InfluxDB measurements, buckets, users, tokens, and configuration;
  - Grafana dashboards, users, and settings stored in its Docker volume;

It preserves:
  - .env credentials, token, bucket name, and retention setting;
  - config/readers.yaml;
  - all local files under data/csv and data/root.
EOF
    read -r -p "Type WIPE DATABASE to continue: " answer
    [[ "$answer" == "WIPE DATABASE" ]] || { echo "Cancelled."; return; }
    require_docker; load_env
    [[ "$OS" == "Darwin" ]] && stop_host_manager
    if [[ "$OS" == "Linux" && -s "$GENERATED_COMPOSE" ]]; then compose_linux down -v --remove-orphans; else compose_base down -v --remove-orphans; fi
    echo "Database/dashboard wipe complete. Existing .env credentials, reader configuration, CSV files, and ROOT files remain unchanged."
}

fresh_install() {
    cat <<EOF
WARNING: freshinstall removes:
  - all lab-dashboard containers and Docker networks;
  - all InfluxDB and Grafana volumes/data;
  - .env credentials and generated Compose state;
  - config/readers.yaml customizations;
  - everything under app/runtime/: launcher logs, PID files, generated files,
    and managed virtual environments.

It preserves only local acquisition files under:
  $PROJECT_DIR/data/

Downloaded Grafana/InfluxDB images are kept as a reusable Docker cache.
EOF
    read -r -p "Type FRESH INSTALL to continue: " answer
    [[ "$answer" == "FRESH INSTALL" ]] || { echo "Cancelled."; return; }

    require_docker
    [[ -f "$READERS_TEMPLATE" ]] || die "Missing clean reader template: $READERS_TEMPLATE"

    if [[ "$OS" == "Darwin" ]]; then
        stop_host_manager
    fi

    local cleanup_env="$ENV_TEMPLATE"
    [[ -s "$ENV_FILE" ]] && cleanup_env="$ENV_FILE"
    local compose_command=(
        docker compose
        --env-file "$cleanup_env"
        -f "$BASE_COMPOSE"
    )
    if [[ "$OS" == "Linux" && -s "$GENERATED_COMPOSE" ]]; then
        compose_command+=(-f "$GENERATED_COMPOSE")
    fi
    if ! "${compose_command[@]}" down -v --remove-orphans; then
        echo "Compose cleanup was incomplete; continuing with project-label cleanup."
    fi

    local container_ids
    container_ids="$(
        docker ps -aq --filter label=com.docker.compose.project=lab-dashboard
    )"
    if [[ -n "$container_ids" ]]; then
        # Docker IDs contain no whitespace other than line separators.
        docker rm -f $container_ids >/dev/null
    fi
    docker rm -f lab-influxdb lab-grafana >/dev/null 2>&1 || true

    local volume
    for volume in \
        lab-dashboard_influxdb-data \
        lab-dashboard_influxdb-config \
        lab-dashboard_grafana-data
    do
        docker volume inspect "$volume" >/dev/null 2>&1 || continue
        docker volume rm "$volume" >/dev/null
    done
    docker network rm lab-dashboard_default >/dev/null 2>&1 || true
    docker image rm "$READER_IMAGE" >/dev/null 2>&1 || true

    rm -f "$ENV_FILE"
    # Everything the launcher created lives in app/runtime/ (keep its .gitkeep).
    find "$RUNTIME_DIR" -mindepth 1 ! -name .gitkeep -exec rm -rf {} +
    # Leftovers from the earlier layout (scripts/, logs/, .venv at the top level).
    rm -rf \
        "$PROJECT_DIR/.venv" \
        "$PROJECT_DIR/.build-venv" \
        "$PROJECT_DIR/build" \
        "$PROJECT_DIR/dist" \
        "$PROJECT_DIR/logs" \
        "$PROJECT_DIR/config/generated.linux.yaml" \
        "$PROJECT_DIR/reader/reader.pid" \
        "$PROJECT_DIR/reader/manager.stop"
    find "$PROJECT_DIR" -maxdepth 1 -type f -name '*.spec' -delete

    mkdir -p \
        "$RUNTIME_DIR/logs" \
        "$PROJECT_DIR/data/csv" \
        "$PROJECT_DIR/data/root"
    touch "$RUNTIME_DIR/.gitkeep"
    cp "$READERS_TEMPLATE" "$READERS_CONFIG"
    init_env

    echo
    echo "Fresh installation state created."
    echo "Preserved local CSV/ROOT files under: $PROJECT_DIR/data"
    echo "Generated new credentials in: $ENV_FILE"
    echo "Reset reader configuration from: $READERS_TEMPLATE"
    echo
    echo "Next:"
    echo "  $0 configure"
    echo "  $0 validate"
    echo "  $0 selftest"
    echo "  $0 start"
}

help_text() {
    cat <<EOF
Usage: $0 {init|configure|validate|startservices|start|stop|restartall|resetscripts|logs|alllogs|status|credentials|secret NAME|guards|retention|selftest|wipedatabase|freshinstall}
  init          generate InfluxDB/Grafana credentials in .env
  configure     set up the reader step by step: port, baud rate, separator, a pasted
                device line (creates matching fields), and saved file types
  validate      validate reader YAML without opening serial ports
  startservices start only InfluxDB and Grafana (useful before hardware is connected)
  start         start databases plus every enabled reader
  stop          stop everything without deleting data
  restartall    stop and start the complete stack
  resetscripts  restart/rebuild only enabled readers and refresh the Grafana dashboards
  logs          follow all reader logs
  alllogs       follow reader, InfluxDB, and Grafana logs
  status        show databases and every reader instance
  credentials   show URLs, usernames, passwords, token location, and which action secrets are set
  secret NAME   store a password or URL for a guard action in .env (asked without showing it)
  guards        show the outlet states (read only) and whether each guard is armed or tripped
  retention     apply INFLUX_RETENTION from .env to the existing default bucket
  selftest      test every enabled sensor configuration, CSV/ROOT writing, and guard actions
                (actions are only checked: nothing is switched and no message is sent)
  wipedatabase  delete InfluxDB/Grafana volumes only; preserve .env, readers.yaml, and data/
  freshinstall  remove all runtime/configuration state but preserve data/csv and data/root
EOF
}

case "${1:-help}" in
    init) init_env; credentials ;;
    configure) configure_readers ;;
    validate) validate_readers ;;
    startservices) start_services ;;
    start) start_all ;;
    stop) stop_all ;;
    restartall) stop_all; start_all ;;
    resetscripts) reset_readers ;;
    logs) reader_logs ;;
    alllogs) all_logs ;;
    status) status ;;
    credentials) credentials ;;
    secret) set_secret "${2:-}" ;;
    guards) show_guards ;;
    retention) apply_retention ;;
    selftest) self_test ;;
    wipedatabase) wipe_database ;;
    freshinstall) fresh_install ;;
    help|-h|--help) help_text ;;
    *) help_text; exit 1 ;;
esac
