#!/usr/bin/env bash
# Requires mongodump, AWS CLI, a private versioned S3 bucket and KMS key.
set -euo pipefail
: "${MONGODB_URI:?Set MONGODB_URI from the deployment secret store}"
: "${BACKUP_BUCKET:?Set a private backup bucket}"
: "${BACKUP_KMS_KEY:?Set the KMS key ARN}"
umask 077
work="$(mktemp -d)"
trap 'rm -f "$work/config.json" "$work/database.archive.gz"; rmdir "$work"' EXIT
export BACKUP_CONFIG="$work/config.json"
python3 - <<'PY'
import json, os
with open(os.environ['BACKUP_CONFIG'], 'w') as f:
    json.dump({'uri': os.environ['MONGODB_URI']}, f)
PY
mongodump --config "$BACKUP_CONFIG" --archive="$work/database.archive.gz" --gzip
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
aws s3 cp "$work/database.archive.gz" "s3://$BACKUP_BUCKET/database/$stamp.archive.gz" \
    --sse aws:kms --sse-kms-key-id "$BACKUP_KMS_KEY" --only-show-errors
# Customer media is independent of the database archive.
aws s3 sync "${APP_DIR:-/home/ubuntu/Mabdel}/Mabdel Backend/uploads" "s3://$BACKUP_BUCKET/media/public" \
    --sse aws:kms --sse-kms-key-id "$BACKUP_KMS_KEY" --only-show-errors
aws s3 sync "${APP_DIR:-/home/ubuntu/Mabdel}/Mabdel Backend/private_uploads" "s3://$BACKUP_BUCKET/media/private" \
    --sse aws:kms --sse-kms-key-id "$BACKUP_KMS_KEY" --only-show-errors
echo "Encrypted database and media backup completed."
