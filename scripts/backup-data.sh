#!/usr/bin/env bash
set -Eeuo pipefail

# Create an encrypted, consistent backup of the Compose /data volume.
# Required: Docker Compose, age, and AGE_RECIPIENT (an age public recipient).

if ! command -v docker >/dev/null 2>&1; then
  echo "docker is required." >&2
  exit 1
fi
if ! command -v age >/dev/null 2>&1; then
  echo "age is required. Install age before creating encrypted backups." >&2
  exit 1
fi
if [[ -z "${AGE_RECIPIENT:-}" ]]; then
  echo "Set AGE_RECIPIENT to the age public recipient; never use a private identity here." >&2
  exit 1
fi

container="$(docker compose ps --all --quiet bot | head -n 1)"
if [[ -z "$container" ]]; then
  echo "No Compose container found for service 'bot'. Run docker compose up at least once." >&2
  exit 1
fi

volume="$(docker inspect --format '{{range .Mounts}}{{if and (eq .Destination "/data") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}' "$container")"
if [[ -z "$volume" ]]; then
  echo "The bot container has no named Docker volume mounted at /data." >&2
  exit 1
fi

was_running="$(docker inspect --format '{{.State.Running}}' "$container")"
output="${1:-backups/noscape-bot-3-$(date -u +%Y%m%dT%H%M%SZ).tar.gz.age}"
if [[ -e "$output" || -L "$output" ]]; then
  echo "Refusing to overwrite existing backup: $output" >&2
  exit 1
fi

mkdir -p "$(dirname "$output")"
umask 077
temp_dir="$(mktemp -d "${output}.tmp.XXXXXX")"
temp_output="$temp_dir/backup.tar.gz.age"
cleanup() {
  local status=$?
  trap - EXIT

  if ! rm -rf -- "$temp_dir"; then
    echo "Warning: could not remove backup temporary directory: $temp_dir" >&2
    if [[ "$status" -eq 0 ]]; then status=1; fi
  fi

  # Always attempt to restore the service state, even if temp cleanup failed.
  if [[ "$was_running" == "true" ]] && ! docker compose start bot >/dev/null; then
    echo "Warning: backup finished but the bot could not be restarted." >&2
    if [[ "$status" -eq 0 ]]; then status=1; fi
  fi

  exit "$status"
}
trap cleanup EXIT

if [[ "$was_running" == "true" ]]; then
  docker compose stop bot >/dev/null
fi

echo "Creating encrypted backup of Docker volume '$volume'..."
docker run --rm --network none --read-only --cap-drop ALL --user 10001:10001 \
  --security-opt no-new-privileges \
  --volume "$volume:/data:ro" alpine:3.21 \
  tar -czf - -C /data . | age --recipient "$AGE_RECIPIENT" --output "$temp_output"

if [[ ! -s "$temp_output" ]]; then
  echo "Backup output is empty; backup failed." >&2
  exit 1
fi
chmod 600 "$temp_output"
# Publish atomically without replacing a path created after the initial existence check.
# The temporary file lives beside the destination, keeping the hard link on one filesystem.
if ! ln -- "$temp_output" "$output"; then
  echo "Could not publish backup without overwriting an existing path: $output" >&2
  exit 1
fi
rm -- "$temp_output"
echo "Encrypted backup created: $output"
