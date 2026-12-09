# Release checklist — Noscape Bot 3

This checklist is the release gate for the first public image, `v0.1.0`.

## Automated checks (GitHub Actions)

- [ ] CI passes on the exact release commit (Ruff, pytest and Gitleaks).
- [ ] Container workflow builds the image on the default branch and on the release tag.
- [ ] CodeQL completes successfully on the release commit.
- [ ] `noscape-manifest.json` and `compose.yaml` reference the same image version.
- [ ] The GHCR package is visible and can be pulled anonymously if the package is intended to be public.

## Discord acceptance

Use a dedicated test server and a test bot, never a production server.

- [ ] Create the bot application and configure its token as a GitHub/host secret; never paste tokens into issues, logs or commits.
- [ ] Enable the Message Content privileged intent for prefix commands.
- [ ] Invite the bot with only the required permissions: View Channels, Send Messages, Embed Links and Read Message History.
- [ ] Start the container with an empty persistent volume and verify a clean login and command registration.
- [ ] Verify administrator-only command access and guild isolation with two test servers.
- [ ] Verify missing token and invalid token startup failures are clear and do not expose secret values.
- [ ] Restart the container and verify configured announcements and credentials persist.

## Twitch acceptance

- [ ] Configure a dedicated test Twitch application for the test server.
- [ ] Verify credential setup, status display and credential removal.
- [ ] Verify a configured channel is detected when live and exactly one announcement is sent.
- [ ] Verify title/category changes update the existing announcement rather than duplicating it.
- [ ] Verify offline transitions and recovery after temporary API errors or rate limits.
- [ ] Verify one server cannot read or use another server's credentials.

## YouTube acceptance

- [ ] Configure a test YouTube Data API key with the required API enabled.
- [ ] Verify channel handles and channel URLs resolve correctly.
- [ ] Verify the initial poll records the latest upload without announcing an old video.
- [ ] Publish a controlled test video and verify exactly one announcement.
- [ ] Verify recovery after quota/rate-limit errors and after a container restart.
- [ ] Verify guild credential isolation.

## Data and operations

- [ ] Confirm the container runs as UID/GID 10001.
- [ ] Confirm the root filesystem is read-only and the only persistent writable mount is `/data`.
- [ ] Run `bash scripts/backup-data.sh` with an age public recipient and verify that the output is encrypted and mode-restricted.\n- [ ] Restore the backup into a separate empty named volume with `scripts/restore-data.sh`; verify UID/GID `10001:10001`, expected JSON files, and bot startup before promoting it.
- [ ] Confirm logs contain no bot token, Twitch client secret or YouTube API key.
- [ ] Document an operator's credential rotation and incident-response procedure.

## Publish

Only publish after every applicable check above is complete.

1. Update `version` and `image` in `noscape-manifest.json`.
2. Update the image tag in `compose.yaml`.
3. Merge the reviewed release PR and wait for CI and CodeQL on the final commit.
4. Create and push the matching annotated Git tag (for example, `v0.1.0`).
5. Wait for the tag-triggered Container image workflow to publish GHCR.
6. Verify the published image can be pulled and the manifest can be consumed by Noscape Launcher.
7. Create the GitHub release notes with migration, configuration and known limitations.

**Current limitation:** automated CI uses mocks and does not possess real Discord, Twitch or YouTube credentials. A green CI is not evidence that the external integrations have passed live acceptance.
