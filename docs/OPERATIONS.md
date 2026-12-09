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

The restore script decrypts and validates the archive before extraction, rejects links and special files, requires an empty target volume, and assigns restored files to UID/GID `10001:10001`. It never modifies the currently mounted bot volume. Use only backups you created or otherwise trust.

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

## Recovery limitations

- API credentials are plaintext inside the running data volume. Encryption protects the backup while stored or transferred; it does not encrypt credentials at rest in the container.
- A backup is consistent because the bot is stopped during the snapshot, but this causes a short service interruption.
- The restore script intentionally restores into a new empty volume. It does not automatically replace the active volume.
- A successful archive validation does not prove that Discord, Twitch, or YouTube integrations work. Complete the live acceptance checklist separately.
