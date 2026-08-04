#!/bin/bash
# Weekly full backup → Backblaze B2 (Sunday in Asia/Beirut; no-ops other days).
# PythonAnywhere: Tasks → Daily schedule (recommended 21:00 UTC ≈ midnight Beirut in summer).
#
# Setup once:
#   1. Create a B2 bucket + Application Key (read/write on that bucket).
#   2. Keep Django secrets in deploy/production.env (same file deploy/update.sh uses).
#   3. Put ONLY B2 secrets in ~/.sama_b2_env (chmod 600), see below.
#   4. pip install boto3  (or pip install -r requirements.txt after deploy)
#   5. Schedule this script daily.
#
# Example ~/.sama_b2_env (ALWAYS use single quotes around values):
#   export B2_KEY_ID='...'
#   export B2_APPLICATION_KEY='...'
#   export B2_BUCKET_NAME='sama-acc-bucket'
#   export B2_ENDPOINT='https://s3.us-east-005.backblazeb2.com'
#   export B2_REGION='us-east-005'

set -euo pipefail

PROJECT_DIR="${HOME}/Sama-Acc"
PROD_ENV="${PROJECT_DIR}/deploy/production.env"
B2_ENV="${HOME}/.sama_b2_env"

load_env_file() {
  local file="$1"
  local line key val
  [[ -f "$file" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line//$'\r'/}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    if [[ "$line" =~ ^export[[:space:]]+([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
    elif [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
    else
      continue
    fi
    if [[ "$val" =~ ^\'(.*)\'$ ]]; then
      val="${BASH_REMATCH[1]}"
    elif [[ "$val" =~ ^\"(.*)\"$ ]]; then
      val="${BASH_REMATCH[1]}"
    fi
    export "$key=$val"
  done < "$file"
}

cd "$PROJECT_DIR"
# shellcheck disable=SC1090
source "${HOME}/.virtualenvs/sama-accounting/bin/activate"

load_env_file "$PROD_ENV"
load_env_file "$B2_ENV"
export DJANGO_SETTINGS_MODULE="${DJANGO_SETTINGS_MODULE:-config.settings.production}"

LOG_DIR="${HOME}/sama_backup_logs"
mkdir -p "$LOG_DIR"
LOG_FILE="${LOG_DIR}/backup_$(date -u +%Y%m%d).log"

{
  echo "==== $(date -u -Iseconds) UTC | backup_to_b2 ===="
  python manage.py backup_to_b2
  echo "==== done ===="
} >>"$LOG_FILE" 2>&1
