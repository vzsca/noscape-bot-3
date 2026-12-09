#!/usr/bin/env bash
set -Eeuo pipefail

# Restore a trusted encrypted backup into a NEW, empty Docker volume.
# Required: Docker Compose, age, AGE_IDENTITY_FILE, and a pre-created volume.

if ! command -v docker >/dev/null 2>&1 || ! command -v age >/dev/null 2>&1; then
  echo "docker and age are required." >&2
  exit 1
fi
if [[ -z "${AGE_IDENTITY_FILE:-}" || ! -f "$AGE_IDENTITY_FILE" || -L "$AGE_IDENTITY_FILE" ]]; then
  echo "Set AGE_IDENTITY_FILE to a regular, non-symlink private age identity file." >&2
  exit 1
fi
if [[ $# -ne 2 ]]; then
  echo "Usage: AGE_IDENTITY_FILE=/secure/path/identity.txt $0 BACKUP.tar.gz.age TARGET_EMPTY_VOLUME" >&2
  exit 1
fi

backup="$1"
volume="$2"
if [[ ! -f "$backup" || -L "$backup" ]]; then
  echo "Backup must be a regular, non-symlink file: $backup" >&2
  exit 1
fi
if ! docker volume inspect "$volume" >/dev/null 2>&1; then
  echo "Target Docker volume does not exist: $volume" >&2
  exit 1
fi

# Refuse volumes attached to any container, including stopped containers.
# This avoids overwriting data used by another service or an old container.
attached_containers="$(docker ps --all --quiet --filter "volume=$volume")"
if [[ -n "$attached_containers" ]]; then
  echo "Refusing to restore into a volume attached to a container." >&2
  exit 1
fi

python_check='import os, sys
sys.exit(0 if not os.listdir("/restore") else 1)'
docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --volume "$volume:/restore:ro" \
  python:3.13-alpine python -c "$python_check" || {
    echo "Target volume must be empty. No files were restored." >&2
    exit 1
  }

# Validate and extract in one pass into a disposable volume. This avoids
# validating one decryption of the backup and extracting a second one.
if [[ ! -r /proc/sys/kernel/random/uuid ]]; then
  echo "A system UUID source is required to create an isolated staging volume." >&2
  exit 1
fi
staging_id="$(tr -d '-' </proc/sys/kernel/random/uuid)"
staging_volume="noscape-restore-$staging_id"
cleanup() {
  local status=$?
  local owner=""

  # Do not let cleanup replace the original command's exit status.
  trap - EXIT

  # Docker volume create is idempotent, so remove only a volume carrying
  # this invocation's ownership label. Never delete a colliding volume.
  if ! owner="$(docker volume inspect --format '{{ index .Labels "com.noscape.restore.owner" }}' "$staging_volume" 2>/dev/null)"; then
    echo "Warning: could not verify cleanup of the plaintext restore staging volume: $staging_volume" >&2
    if [[ "$status" -eq 0 ]]; then status=1; fi
  elif [[ "$owner" == "$staging_id" ]]; then
    if ! docker volume rm "$staging_volume" >/dev/null 2>&1; then
      echo "Warning: could not remove this run's plaintext restore staging volume: $staging_volume" >&2
      if [[ "$status" -eq 0 ]]; then status=1; fi
    fi
  fi

  exit "$status"
}
trap cleanup EXIT
docker volume create --label "com.noscape.restore.owner=$staging_id" "$staging_volume" >/dev/null
staging_owner="$(docker volume inspect --format '{{ index .Labels "com.noscape.restore.owner" }}' "$staging_volume")"
if [[ "$staging_owner" != "$staging_id" ]]; then
  echo "Staging volume name collision; refusing to use an unowned volume." >&2
  exit 1
fi

restore_archive='import os, sys, tarfile
root = "/restore"
max_members = 10000
max_file_bytes = 256 * 1024 * 1024
max_total_bytes = 1024 * 1024 * 1024
count = 0
total_bytes = 0
seen_paths = set()
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as archive:
    for member in archive:
        count += 1
        if count > max_members:
            raise SystemExit("Backup contains too many archive entries.")
        if not (member.isdir() or member.isreg()):
            raise SystemExit("Backup contains a link or special file; refusing restore.")
        safe_member = tarfile.data_filter(member, root)
        # Normalize after filtering: data_filter may strip a leading slash,
        # so distinct archive names can otherwise resolve to the same target.
        normalized = os.path.normpath(safe_member.name)
        if normalized in seen_paths:
            raise SystemExit("Backup contains duplicate archive paths.")
        seen_paths.add(normalized)
        if safe_member.isreg():
            if safe_member.size < 0 or safe_member.size > max_file_bytes:
                raise SystemExit("Backup contains a file exceeding the restore size limit.")
            total_bytes += safe_member.size
            if total_bytes > max_total_bytes:
                raise SystemExit("Backup exceeds the total restore size limit.")
        archive.extract(safe_member, path=root, filter="data")
if count == 0:
    raise SystemExit("Backup archive is empty.")
for current, directories, files in os.walk(root, followlinks=False):
    os.chown(current, 10001, 10001)
    for name in directories + files:
        path = os.path.join(current, name)
        if os.path.islink(path):
            raise SystemExit("Unexpected symbolic link after extraction.")
        os.chown(path, 10001, 10001)'
echo "Validating and extracting encrypted backup into temporary staging volume..."
age --decrypt --identity "$AGE_IDENTITY_FILE" "$backup" | \
  docker run --rm -i --network none --read-only --cap-drop ALL --cap-add CHOWN \
    --security-opt no-new-privileges --volume "$staging_volume:/restore" \
    python:3.13-alpine python -c "$restore_archive"

# Re-check attachment and emptiness immediately before publishing. The earlier
# preflight can be separated from publication by a lengthy decrypt/extract.
attached_containers="$(docker ps --all --quiet --filter "volume=$volume")"
if [[ -n "$attached_containers" ]]; then
  echo "Refusing to publish: target volume became attached to a container." >&2
  exit 1
fi
copy_archive='import os, shutil, tempfile
source = "/staging"
target = "/restore"
if os.listdir(target):
    raise SystemExit("Target volume is no longer empty. No files were published.")
temporary = tempfile.mkdtemp(prefix=".noscape-restore-", dir=target)
published = []
try:
    shutil.copytree(source, temporary, dirs_exist_ok=True, copy_function=shutil.copy2)
    for current, directories, files in os.walk(temporary, followlinks=False):
        os.chown(current, 10001, 10001)
        for name in directories + files:
            path = os.path.join(current, name)
            if os.path.islink(path):
                raise SystemExit("Unexpected symbolic link while publishing restored data.")
            os.chown(path, 10001, 10001)
    # Move only fully copied top-level entries into the volume root.
    for name in os.listdir(temporary):
        os.replace(os.path.join(temporary, name), os.path.join(target, name))
        published.append(name)
except BaseException:
    # The target was empty at entry; roll back entries created by this run.
    for name in reversed(published):
        path = os.path.join(target, name)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.unlink(path)
    raise
finally:
    shutil.rmtree(temporary, ignore_errors=False)'
echo "Publishing validated data into empty target volume '$volume'..."
# The source may contain mode-0600 files owned by UID 10001, while the
# fresh target volume is root-owned. DAC_OVERRIDE is needed only for this
# controlled copy; CHOWN normalizes ownership for the application afterward.
docker run --rm --network none --read-only --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE \
  --security-opt no-new-privileges \
  --volume "$staging_volume:/staging:ro" --volume "$volume:/restore" \
  python:3.13-alpine python -c "$copy_archive"

echo "Restore completed. Review the volume contents, then point Compose at '$volume' before starting the bot."
