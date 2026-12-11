#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
export LUCKY_JET_V9_DATA_DIR="${LUCKY_JET_V9_DATA_DIR:-/data/lucky_jet_v9_fadehost_clean/data_v9}"
export LUCKY_JET_V9_BACKUP_DIR="${LUCKY_JET_V9_BACKUP_DIR:-/data/lucky_jet_v9_fadehost_clean/backups}"
mkdir -p "$LUCKY_JET_V9_DATA_DIR" "$LUCKY_JET_V9_BACKUP_DIR"
exec python -m gunicorn --workers 1 --threads 4 --bind "0.0.0.0:${PORT:-8080}" --timeout 120 --graceful-timeout 30 wsgi:app
