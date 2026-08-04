#!/bin/bash
# Weekly full backup → Backblaze B2 (Sunday in Asia/Beirut; no-ops other days).
# PythonAnywhere: Tasks → Daily schedule (recommended 21:00 UTC ≈ midnight Beirut in summer).
#
# Setup once:
#   1. Create a B2 bucket + Application Key (read/write on that bucket).
#   2. Put secrets in ~/.sama_b2_env (chmod 600), see below.
#   3. pip install boto3  (or pip install -r requirements.txt after deploy)
#   4. Schedule this script daily.
#
# Example ~/.sama_b2_env:
#   export B2_KEY_ID=...
#   export B2_APPLICATION_KEY=...
#   export B2_BUCKET_NAME=sama-acc-backups
#   export B2_ENDPOINT=https://s3.us-west-004.backblazeb2.com
#   export B2_REGION=us-west-004
#   # plus the same DJANGO_* exports used by the web app / WSGI

set -euo pipefail

ENV_FILE="${HOME}/.sama_b2_env"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

cd "${HOME}/Sama-Acc"
# shellcheck disable=SC1090
source "${HOME}/.virtualenvs/sama-accounting/bin/activate"

export DJANGO_SETTINGS_MODULE="${DJANGO_SETTINGS_MODULE:-config.settings.production}"

# Log to a rotating-friendly path under the home directory.
LOG_DIR="${HOME}/sama_backup_logs"
mkdir -p "$LOG_DIR"
LOG_FILE="${LOG_DIR}/backup_$(date -u +%Y%m%d).log"

{
  echo "==== $(date -u -Iseconds) UTC | backup_to_b2 ===="
  python manage.py backup_to_b2
  echo "==== done ===="
} >>"$LOG_FILE" 2>&1
