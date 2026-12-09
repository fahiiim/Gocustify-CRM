#!/usr/bin/env bash
# Restore only into a fresh, explicitly named validation database.
set -euo pipefail
: "${MONGODB_URI:?Set the staging MongoDB connection URI}"
: "${SOURCE_DATABASE:?Name the database stored in the archive}"
: "${RESTORE_DATABASE:?Use a fresh gocustify_restore_* database name}"
: "${BACKUP_ARCHIVE:?Path to the downloaded encrypted-backup archive after S3 decryption}"
[[ "$RESTORE_DATABASE" =~ ^gocustify_restore_[a-zA-Z0-9_]+$ ]] || exit 1
[[ "$RESTORE_DATABASE" != "$SOURCE_DATABASE" ]] || exit 1
[[ -f "$BACKUP_ARCHIVE" ]] || exit 1
umask 077
config="$(mktemp)"
trap 'rm -f "$config"' EXIT
export RESTORE_CONFIG="$config"
python3 - <<'PY'
import json, os
from pymongo import MongoClient
client = MongoClient(os.environ['MONGODB_URI'])
if os.environ['RESTORE_DATABASE'] in client.list_database_names():
    raise SystemExit('Choose a new validation database; the target already exists.')
with open(os.environ['RESTORE_CONFIG'], 'w') as f:
    json.dump({'uri': os.environ['MONGODB_URI']}, f)
PY
mongorestore --config "$config" --gzip --archive="$BACKUP_ARCHIVE" \
    --nsInclude "$SOURCE_DATABASE.*" --nsFrom "$SOURCE_DATABASE.*" --nsTo "$RESTORE_DATABASE.*"
echo "Validation restore completed. Verify collection counts, attachments and representative records before signing off recovery."
