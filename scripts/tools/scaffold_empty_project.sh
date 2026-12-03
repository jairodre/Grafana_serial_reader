#!/usr/bin/env bash
set -euo pipefail

PROJECT_PATH="${1:-lab-dashboard}"
[[ ! -e "$PROJECT_PATH" ]] || { echo "ERROR: $PROJECT_PATH already exists" >&2; exit 1; }

mkdir -p "$PROJECT_PATH"/{config,reader/bin,tests,data/csv,data/root,logs,scripts/tools,docs,grafana/provisioning/datasources,grafana/provisioning/dashboards,grafana/dashboards}
touch "$PROJECT_PATH"/{README.md,.gitignore,compose.yaml}
touch "$PROJECT_PATH"/config/{env.example,readers.example.yaml,readers.yaml}
touch "$PROJECT_PATH"/reader/{Dockerfile,requirements.txt,requirements-build.txt,serial_reader.py,reader_manager.py}
touch "$PROJECT_PATH"/docs/{IMPLEMENTATION_GUIDE.md,VALIDATION.md}
touch "$PROJECT_PATH"/{reader/bin,data/csv,data/root,logs}/.gitkeep
touch "$PROJECT_PATH"/scripts/{dashboard.sh,dashboard.ps1,package_reader_mac.sh,package_reader_windows.ps1,use_external_data.sh,remove_external_data.sh}
touch "$PROJECT_PATH"/scripts/tools/{scaffold_empty_project.sh,scaffold_empty_project.ps1}
touch "$PROJECT_PATH"/grafana/provisioning/datasources/influxdb.yaml
touch "$PROJECT_PATH"/grafana/provisioning/dashboards/default.yaml
touch "$PROJECT_PATH"/grafana/dashboards/serial-overview.json
touch "$PROJECT_PATH"/grafana/dashboards/serial-by-sensor.json
find "$PROJECT_PATH" -print
