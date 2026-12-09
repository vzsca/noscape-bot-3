# Backup and restore operations

The `/data` volume contains announcement configuration and plaintext Twitch/YouTube API credentials. Treat every backup as a secret.

## Prerequisites

- Docker Compose v2.
- [age](https://age-encryption.org/) installed on the operator workstation.
- A private age identity stored outside the repository and protected by the operating system.

Generate an identity once:

```bash
mkdir -p "$HOME/.config/age"
age-keygen -o "$HOME/.config/age/noscape-bot-3.txt"
```

Keep the private identity file in a secure location. The public recipient printed by `age-keygen` is safe to use for encryption; never put the private identity in the repository, container, or chat.

## Create an encrypted backup

Run this from the directory containing `compose.yaml`. Set `AGE_RECIPIENT` to the public `age1...` recipient:

```bash
AGE_RECIPIENT='age1...' bash scripts/backup-data.sh
```

An optional output path can be supplied:

```bash
AGE_RECIPIENT='age1...' bash scripts/backup-data.sh /secure/backups/noscape-bot-3.tar.gz.age
```

The script discovers the actual named volume mounted at `/data`, stops the bot for a consistent snapshot, streams the archive directly into age encryption, writes the result with restrictive permissions, and restarts the bot if it was running before the backup. It refuses to overwrite an existing backup. The unencrypted archive is never written to the workstation.

Store the encrypted file separately from the Docker host. Keep more than one backup and periodically verify that the private identity can decrypt one.

## Restore into a new volume

Do not restore over the active volume. Create a separate empty named volume first:

```bash
docker volume create noscape_bot_3_restore
AGE_IDENTITY_FILE="$HOME/.config/age/noscape-bot-3.txt" \
  bash scripts/restore-data.sh /secure/backups/noscape-bot-3.tar.gz.age noscape_bot_3_restore
```

The restore script requires an empty target volume and refuses any volume attached to a container, including stopped containers. Its temporary staging volume uses a per-run UUID and an ownership label; cleanup removes only a staging volume carrying that run's label, preventing a name collision from deleting unrelated data. It decrypts, validates, and extracts the archive in one pass into a disposable staging volume. It rejects links and special files, duplicate normalized paths, more than 10,000 entries, individual files larger than 256 MiB, or more than 1 GiB of total uncompressed file data. These limits prevent unexpectedly large archives from exhausting the Docker host; only after validation succeeds does the script re-check that the target is still unattached, then the publisher checks that the mounted target is empty inside the same container immediately before copying the contents and assigning UID/GID `10001:10001`. Keep the target unused throughout the operation; Docker does not provide an atomic reservation of a named volume against a concurrent container attachment. The staging volume is removed on exit. The target volume is not modified when decryption or archive validation fails. Keep the bot stopped and do not use the target volume concurrently during restore; the publisher first copies into a temporary directory on the target volume, then moves fully copied top-level entries into place; if publication fails, it removes entries already moved by that run. If cleanup itself fails, discard the target and retry with a new empty volume. Use only backups you created or otherwise trust.

Inspect the restored volume before switching the bot to it:

```bash
docker run --rm --network none --read-only \
  --volume noscape_bot_3_restore:/restore:ro alpine:3.21 \
  ls -la /restore
```

To test the restored data with the bot, stop the existing service and temporarily point the Compose volume declaration at the restored volume:

```yaml
volumes:
  noscape_bot_3_data:
    external: true
    name: noscape_bot_3_restore
```

Then run `docker compose up -d` and verify the bot starts, sees the expected announcements, and reports the expected API configuration status. Keep the original volume untouched until the restored instance has been validated. After testing, restore the original Compose volume declaration if you are not promoting the restored volume.

## Announcement delivery behavior

The announcement pollers use persisted state to resume after ordinary API or Discord failures:

- Twitch records each confirmed state transition immediately after the corresponding send or message edit succeeds.
- YouTube records each upload immediately after its announcement succeeds. It checks at most the 10 most recent uploads per channel and announces unseen uploads oldest-first.
- YouTube API quota/permission responses, rate limits, transient HTTP errors, and transport failures trigger a per-API-key cooldown to avoid repeatedly hitting an unhealthy endpoint.
- Twitch authentication and Helix rate-limit, timeout, server-error, and transport failures trigger a per-credential cooldown; failed lookups do not overwrite the last known stream state.
- A newly configured YouTube announcement stores the current latest upload as its baseline; it does not replay the channel's existing upload history.
- If a state write fails while the bot is running, the poller retains the update in memory and retries the write on a later poll. It does not intentionally repeat the acknowledged operation while that pending update remains in memory.
- Pending updates are not a durable outbox. If the process stops after Discord accepts a message but before the corresponding local state write succeeds, the operation may be repeated after restart. Delivery is therefore not exactly-once.
- If the previous YouTube upload marker is older than the 10-item recovery window, the bot can only catch up the 10 uploads returned by that window; older uploads are skipped.

For release validation, test both a normal restart and a forced stop during announcement delivery in a non-production Discord server. Confirm the expected behavior and check for duplicate messages before enabling production announcements.

## Recovery limitations

- API credentials are plaintext inside the running data volume. Encryption protects the backup while stored or transferred; it does not encrypt credentials at rest in the container.
- A backup is consistent because the bot is stopped during the snapshot, but this causes a short service interruption.
- The restore script intentionally restores into a new empty volume. It does not automatically replace the active volume.
- A successful archive validation does not prove that Discord, Twitch, or YouTube integrations work. Complete the live acceptance checklist separately.
