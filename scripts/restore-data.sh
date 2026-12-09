#!/usr/bin/env bash
set -Eeuo pipefail

# Restore a trusted encrypted backup into a NEW, empty Docker volume.
# Required: Docker Compose, age, AGE_IDENTITY_FILE, and a pre-created volume.

if ! command -v docker >/dev/null 2>&1 || ! command -v age >/dev/null 2>&1; then
  echo "docker and age are required." >&2
  exit 1
fi
if [[ -z "${AGE_IDENTITY_FILE:-}" || ! -f "$AGE_IDENTITY_FILE" ]]; then
  echo "Set AGE_IDENTITY_FILE to the private age identity file." >&2
  exit 1
fi
if [[ $# -ne 2 ]]; then
  echo "Usage: AGE_IDENTITY_FILE=/secure/path/identity.txt $0 BACKUP.tar.gz.age TARGET_EMPTY_VOLUME" >&2
  exit 1
fi

backup="$1"
volume="$2"
if [[ ! -f "$backup" ]]; then
  echo "Backup file not found: $backup" >&2
  exit 1
fi
if ! docker volume inspect "$volume" >/dev/null 2>&1; then
  echo "Target Docker volume does not exist: $volume" >&2
  exit 1
fi

container="$(docker compose ps --all --quiet bot | head -n 1)"
if [[ -n "$container" ]]; then
  attached="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$container")"
  if [[ "$attached" == "$volume" ]]; then
    echo "Refusing to restore into the volume currently mounted by the bot." >&2
    exit 1
  fi
fi

python_check='import os, sys
sys.exit(0 if not os.listdir("/restore") else 1)'
docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --volume "$volume:/restore" \
  python:3.13-alpine python -c "$python_check" || {
    echo "Target volume must be empty. No files were restored." >&2
    exit 1
  }

validate_archive='import sys, tarfile
count = 0
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as archive:
    for member in archive:
        if not (member.isdir() or member.isreg()):
            raise SystemExit("Backup contains a link or special file; refusing restore.")
        tarfile.data_filter(member, "/restore")
        count += 1
if count == 0:
    raise SystemExit("Backup archive is empty.")'
echo "Validating encrypted backup archive..."
age --decrypt --identity "$AGE_IDENTITY_FILE" "$backup" | \
  docker run --rm -i --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges python:3.13-alpine \
    python -c "$validate_archive"

restore_archive='import os, sys, tarfile
root = "/restore"
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as archive:
    for member in archive:
        if not (member.isdir() or member.isreg()):
            raise SystemExit("Backup contains a link or special file; refusing restore.")
        archive.extract(member, path=root, filter="data")
for current, directories, files in os.walk(root, followlinks=False):
    os.chown(current, 10001, 10001)
    for name in directories + files:
        path = os.path.join(current, name)
        if os.path.islink(path):
            raise SystemExit("Unexpected symbolic link after extraction.")
        os.chown(path, 10001, 10001)'
echo "Restoring into empty Docker volume '$volume'..."
age --decrypt --identity "$AGE_IDENTITY_FILE" "$backup" | \
  docker run --rm -i --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --volume "$volume:/restore" \
    python:3.13-alpine python -c "$restore_archive"

echo "Restore completed. Review the volume contents, then point Compose at '$volume' before starting the bot."
