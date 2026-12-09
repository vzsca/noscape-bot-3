# Noscape Bot 3

Dedicated Discord bot for Twitch live-stream and YouTube upload announcements. It is designed to run as an isolated container managed by Noscape Launcher.

## Features

- Twitch live detection with stream title/category updates
- YouTube latest-upload detection
- Per-server API credentials configured privately through Discord modals
- Per-server announcement channels and message templates
- Persistent configuration in the `/data` volume
- Docker-friendly stdout logging and non-root runtime

## Commands

- `n!create_annonce` — configure a Twitch or YouTube announcement
- `n!annonces` — list this server's announcements
- `n!test_annonce <id>` — send a test announcement
- `n!delete_annonce <id>` — delete an announcement
- `n!set_api twitch|yt` — configure API credentials for this server
- `n!api_status` — show whether API credentials are configured
- `n!clear_api twitch|yt` — remove credentials

Commands require Discord administrator permissions. The bot needs the Message Content privileged intent for the prefix-based setup flow. Enable that privileged intent in the Discord Developer Portal. Grant the bot View Channels, Send Messages, Embed Links and Read Message History permissions in the announcement channels.

## Configuration

Required environment variable: `DISCORD_TOKEN`. Optional: `BOT_PREFIX` (default `n!`), `NOSCAPE_DATA_DIR` (default repository directory), and `NOSCAPE_LOG_FILE` (empty means stdout only).

Twitch Client ID/Secret and YouTube Data API key are configured per Discord server with `set_api`; they are stored in the persistent data directory with restrictive file permissions on POSIX systems. **Credentials are stored as plaintext JSON at rest, not encrypted.** File permissions reduce exposure to other local users but do not protect secrets from a host administrator, a compromised container/host, or unprotected backups. Restrict access to `/data`, protect backups, never commit credentials, and rotate any key that may have been exposed.

## Local development

```bash
python -m pip install -r requirements.txt
cp .env.example .env
python main.py
```

## Docker deployment

The image runs as UID/GID 10001 and persists data in `/data`. For a standalone deployment:

1. Copy `.env.example` to `.env` and set `DISCORD_TOKEN`.
2. Review `compose.yaml` and start the service:

```bash
docker compose pull
docker compose up -d
docker compose logs -f bot
```

The Compose service uses a persistent named volume, a read-only container filesystem, drops Linux capabilities, and prevents privilege escalation. Back up the `noscape_bot_3_data` volume securely; it contains plaintext API credentials.

Noscape Launcher installs the image from GHCR using `noscape-manifest.json`. The manifest and Compose image version must be updated together for each release.

See [the release checklist](docs/RELEASE-CHECKLIST.md) before publishing a version. Operators can use the [encrypted backup and restore runbook](docs/OPERATIONS.md) for persistent data recovery. Automated tests do not replace live Discord, Twitch and YouTube acceptance checks.

## Persistent data, backups and recovery

The container runs as UID/GID `10001:10001` and writes its state under `/data`. A bind-mounted host directory must be writable by that UID/GID; for example, prepare the directory on the host with ownership assigned to `10001:10001`. Existing named volumes created with different ownership may also need their permissions corrected before the bot can write to them.

The `/data` directory contains announcement state and API credentials. Credentials are plaintext JSON, so backups must be treated as secrets: restrict who can read them, store them in a protected location, and never commit them to Git.

Use the encrypted backup and restore scripts in [the operations runbook](docs/OPERATIONS.md) rather than copying the live data directory manually. The backup script stops the bot for a consistent snapshot, encrypts the archive directly with `age`, and refuses to overwrite an existing backup. The restore script validates the archive in an isolated staging volume and restores only into a separate empty named volume; it never replaces the active volume automatically. Keep the original volume untouched until the restored instance has been inspected and validated. Backups contain plaintext API credentials before encryption and must be treated as secrets. Do not edit the JSON files while the bot is running.

## Announcement templates

Twitch placeholders: `{streamer}`, `{title}`, `{game}`, `{url}`.
YouTube placeholders: `{channel}`, `{title}`, `{url}`.

Polling intervals are 60 seconds for Twitch and 120 seconds for YouTube. The first observed state is recorded without sending an announcement, preventing old streams/videos from being announced immediately after setup.

## Delivery and persistence guarantees

When Discord accepts an announcement but the local state write fails, Twitch and YouTube keep the pending state update in memory and retry the write on the next polling cycle without sending the same announcement again. This protects against duplicates while the process remains running. A process restart before the pending write succeeds can still cause a duplicate, because Discord delivery and the local JSON file are separate systems and the bot does not guarantee crash-safe exactly-once delivery. Keep the persistent `/data` volume writable and monitor storage errors in the container logs.
