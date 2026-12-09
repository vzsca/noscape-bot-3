"""Twitch integration with guild-safe credentials and bounded API caching."""

import asyncio
import logging
import time
from urllib.parse import urlparse

import aiohttp
import discord
from discord.ext import commands, tasks

import announcement_store as store
from announcement_runtime import is_current_announcement, operation_lock
import integration_config
from discord_delivery import resolve_guild_channel

logger = logging.getLogger("noscape-bot-3")
CACHE_TTL = 300
STREAM_CACHE_TTL = 60
HELIX_MAX_LOGINS = 100  # Twitch Helix accepts at most 100 user_login values per request
TWITCH_BACKOFF_SECONDS = 120
TRANSIENT_HTTP_STATUSES = {408, 429}


class TwitchCog(commands.Cog, name="Twitch"):
    def __init__(self, bot):
        self.bot = bot
        self._tokens = {}
        self._stream_cache = {}
        self._backoff_until = {}
        # Retry state persistence without repeating a Discord send in this process.
        self._pending_state_updates = {}
        self._session = None
        self.twitch_task.start()

    def cog_unload(self):
        self.twitch_task.cancel()
        if self._session and not self._session.closed:
            asyncio.create_task(self._session.close())
        self._session = None

    def _prune_caches(self):
        now = time.time()
        self._tokens = {k: v for k, v in self._tokens.items() if now < v[1]}
        self._stream_cache = {k: v for k, v in self._stream_cache.items() if now - v[1] < CACHE_TTL}
        self._backoff_until = {k: v for k, v in self._backoff_until.items() if now < v}

    def _apply_backoff(self, credential_key):
        self._backoff_until[credential_key] = time.time() + TWITCH_BACKOFF_SECONDS

    async def _get_session(self):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._session

    @staticmethod
    def _extract_twitch_login(url):
        try:
            parsed = urlparse(url.strip())
            if parsed.username is not None or parsed.password is not None or parsed.port not in {None, 80, 443}:
                return None
            host = parsed.hostname
            if not host:
                return None
            if parsed.scheme not in {"http", "https"} or host not in {"twitch.tv", "www.twitch.tv"}:
                return None
            login = parsed.path.strip("/").split("/")[0].lower()
            if not login or login in {"directory", "downloads", "jobs", "p", "search", "settings", "subscriptions", "videos"}:
                return None
            return login
        except ValueError:
            return None

    async def _get_access_token(self, session, guild_id):
        credentials = await asyncio.to_thread(integration_config.get_twitch_credentials, guild_id)
        if not credentials:
            return None
        client_id, client_secret = credentials
        key = (client_id, client_secret)
        cached = self._tokens.get(key)
        if cached and time.time() < cached[1]:
            return client_id, cached[0]
        try:
            async with session.post(
                "https://id.twitch.tv/oauth2/token",
                params={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "client_credentials",
                },
            ) as response:
                if response.status != 200:
                    if response.status in TRANSIENT_HTTP_STATUSES or 500 <= response.status < 600:
                        self._apply_backoff(key)
                        logger.warning("Twitch authentication returned HTTP %s; backing off.", response.status)
                    else:
                        logger.warning("Twitch authentication failed (HTTP %s).", response.status)
                    return None
                data = await response.json()
                if not isinstance(data, dict) or not isinstance(data.get("access_token"), str) or not data.get("access_token"):
                    self._apply_backoff(key)
                    logger.warning("Twitch authentication returned an invalid response; backing off.")
                    return None
                token = data["access_token"]
                expires_in = int(data.get("expires_in", 0) or 0)
                self._tokens[key] = (token, time.time() + max(30, expires_in - 60))
                return client_id, token
        except (aiohttp.ClientError, asyncio.TimeoutError, TypeError, ValueError) as exc:
            # aiohttp exceptions may include the request URL, which contains client_secret.
            self._apply_backoff(key)
            logger.warning("Twitch authentication request failed (%s); backing off.", type(exc).__name__)
            return None

    async def _get_streams(self, session, guild_id, logins):
        """Fetch live status in batches; missing keys mean the API could not verify them."""
        credentials = await asyncio.to_thread(integration_config.get_twitch_credentials, guild_id)
        if not credentials:
            return {}
        client_id, client_secret = credentials
        credential_key = (client_id, client_secret)
        if time.time() < self._backoff_until.get(credential_key, 0):
            return {}

        now = time.time()
        results = {}
        missing = []
        for login in dict.fromkeys(logins):
            cached = self._stream_cache.get((client_id, login))
            if cached and now - cached[1] < STREAM_CACHE_TTL:
                results[login] = cached[0]
            else:
                missing.append(login)
        if not missing:
            return results

        auth = await self._get_access_token(session, guild_id)
        if not auth:
            return results
        client_id, token = auth

        for offset in range(0, len(missing), HELIX_MAX_LOGINS):
            chunk = missing[offset:offset + HELIX_MAX_LOGINS]
            try:
                async with session.get(
                    "https://api.twitch.tv/helix/streams",
                    headers={"Client-Id": client_id, "Authorization": f"Bearer {token}"},
                    params=[("user_login", login) for login in chunk] + [("first", str(len(chunk)))],
                ) as response:
                    if response.status == 401:
                        self._tokens.pop(credential_key, None)
                        break
                    if response.status != 200:
                        if response.status in TRANSIENT_HTTP_STATUSES or 500 <= response.status < 600:
                            self._apply_backoff(credential_key)
                            logger.warning("Twitch API returned HTTP %s; backing off.", response.status)
                        else:
                            logger.warning("Twitch API returned HTTP %s.", response.status)
                        break
                    payload = await response.json()
                    streams = payload.get("data") if isinstance(payload, dict) else None
                    if not isinstance(streams, list) or any(not isinstance(stream, dict) for stream in streams):
                        self._apply_backoff(credential_key)
                        logger.warning("Twitch API returned an invalid response; backing off.")
                        break
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                # Avoid logging exception text: request diagnostics can expose sensitive URLs.
                self._apply_backoff(credential_key)
                logger.warning(
                    "Unable to check %s Twitch channel(s) (%s); backing off.",
                    len(chunk),
                    type(exc).__name__,
                )
                break

            live = {}
            requested = set(chunk)
            for stream in streams:
                login = str(stream.get("user_login", "")).lower()
                if login in requested:
                    live[login] = {
                        "streamer": login,
                        "title": stream.get("title", ""),
                        "game": stream.get("game_name", ""),
                        "url": f"https://www.twitch.tv/{login}",
                        "stream_id": str(stream.get("id") or "") or None,
                    }
            checked_at = time.time()
            for login in chunk:
                results[login] = live.get(login)
                self._stream_cache[(client_id, login)] = (live.get(login), checked_at)
        return results

    async def _get_stream_data(self, session, guild_id, login):
        """Single-channel compatibility wrapper; unknown and offline both return None."""
        return (await self._get_streams(session, guild_id, [login])).get(login)

    @staticmethod
    def _format_message(message, data):
        for key in ("streamer", "title", "game", "url"):
            message = message.replace("{" + key + "}", str(data.get(key, "")))
        return message[:2000]

    async def _send_announcement(self, announcement, stream_data):
        channel_id = announcement.get("channel_id")
        guild_id = announcement.get("guild_id")
        template = announcement.get("message")
        if not channel_id or not guild_id or not template:
            return None

        channel = await resolve_guild_channel(self.bot, guild_id, channel_id)
        if channel is None:
            return None

        try:
            return await channel.send(
                self._format_message(template, stream_data),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            logger.warning("Missing permission to send Twitch announcement (guild=%s, channel=%s).", guild_id, channel_id)
            return None
        except discord.NotFound:
            logger.warning("Twitch announcement channel disappeared (guild=%s, channel=%s).", guild_id, channel_id)
            return None
        except discord.HTTPException:
            logger.warning("Discord rejected Twitch announcement (guild=%s, channel=%s).", guild_id, channel_id)
            return None

    async def _update_announcement_message(self, announcement, stream_data):
        template = str(announcement.get("message") or "")
        if not any(placeholder in template for placeholder in ("{title}", "{game}")):
            return False

        message_id = announcement.get("discord_message_id")
        channel_id = announcement.get("channel_id")
        guild_id = announcement.get("guild_id")
        if not message_id or not channel_id or not guild_id:
            return False

        channel = await resolve_guild_channel(self.bot, guild_id, channel_id)
        if channel is None:
            return False

        try:
            message = await channel.fetch_message(int(message_id))
            await message.edit(
                content=self._format_message(announcement["message"], stream_data),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            logger.warning(
                "Failed to update Twitch announcement for guild %s, announcement %s.",
                guild_id,
                announcement.get("id"),
            )
            return False

    async def test_announcement(self, announcement):
        login = self._extract_twitch_login(announcement.get("source_url", ""))
        if not login or not announcement.get("guild_id"):
            return False
        message = await self._send_announcement(
            announcement,
            {
                "streamer": login,
                "title": "Test stream",
                "game": "Test category",
                "url": f"https://www.twitch.tv/{login}",
            },
        )
        return message is not None

    @tasks.loop(seconds=60)
    async def twitch_task(self):
        try:
            await self._poll_twitch_announcements()
        except Exception:
            logger.exception("Unexpected Twitch polling failure; the next cycle will retry.")

    async def _poll_twitch_announcements(self):
        self._prune_caches()
        data = await asyncio.to_thread(store.load)
        announcements = [
            a
            for a in data["announcements"]
            if a.get("type") == "twitch" and a.get("guild_id")
        ]
        if not announcements:
            return

        session = await self._get_session()
        if not hasattr(self, "_pending_state_updates"):
            self._pending_state_updates = {}
        updates = {key: dict(value) for key, value in self._pending_state_updates.items()}
        expected_identity = {
            (int(item["guild_id"]), item.get("id")): (
                item.get("type"), item.get("source_url"), item.get("channel_id"), item.get("message")
            )
            for item in announcements
        }

        async def checkpoint(announcement_key, fields):
            """Persist one confirmed Discord/state transition before continuing."""
            identity = expected_identity.get(announcement_key)

            def apply_progress(current):
                for stored in current["announcements"]:
                    key = (stored.get("guild_id"), stored.get("id"))
                    if key == announcement_key and (
                        stored.get("type"),
                        stored.get("source_url"),
                        stored.get("channel_id"),
                        stored.get("message"),
                    ) == identity:
                        stored.update(fields)
                        return True
                return False

            saved, _ = await asyncio.to_thread(store.transaction, apply_progress)
            if not saved:
                self._pending_state_updates[announcement_key] = dict(fields)
                logger.error(
                    "Could not persist Twitch state for guild %s, announcement %s; retaining it for retry.",
                    announcement_key[0],
                    announcement_key[1],
                )
                return False

            self._pending_state_updates.pop(announcement_key, None)
            return True

        # Share lookups across announcements and guilds using the same API identity.
        targets = {}
        parsed = []
        for announcement in announcements:
            guild_id = int(announcement["guild_id"])
            login = self._extract_twitch_login(announcement.get("source_url", ""))
            credentials = await asyncio.to_thread(integration_config.get_twitch_credentials, guild_id)
            if not login or not credentials:
                continue
            parsed.append((announcement, login, credentials))
            targets.setdefault(credentials, (guild_id, set()))[1].add(login)

        credential_keys = list(targets)
        fetched = await asyncio.gather(
            *(
                self._get_streams(session, targets[key][0], sorted(targets[key][1]))
                for key in credential_keys
            )
        )
        statuses = dict(zip(credential_keys, fetched, strict=True))

        for announcement, login, credentials in parsed:
            guild_id = int(announcement["guild_id"])
            if (guild_id, announcement.get("id")) in updates:
                continue  # retry persistence first; do not repeat an already-sent announcement
            result = statuses.get(credentials, {})
            if login not in result:
                continue  # transient API failure: preserve the last known state
            stream = result[login]
            is_live = stream is not None
            announcement_key = (guild_id, announcement.get("id"))

            async with operation_lock(self.bot, guild_id, announcement_key[1]):
                if not await is_current_announcement(announcement):
                    continue  # deletion or replacement won the race; do not deliver stale data
                current_stream_id = stream.get("stream_id") if is_live else None
                if "was_live" not in announcement or announcement.get("was_live") is None:
                    await checkpoint(
                        announcement_key,
                        {
                            "was_live": is_live,
                            "stream_id": current_stream_id if is_live else None,
                        },
                    )
                    continue

                was_live = bool(announcement.get("was_live", False))

                if is_live and not was_live:
                    sent_message = await self._send_announcement(announcement, stream)
                    if sent_message is not None:
                        await checkpoint(
                            announcement_key,
                            {
                                "was_live": True,
                                "stream_id": current_stream_id,
                                "discord_message_id": sent_message.id,
                                "last_title": str(stream.get("title", "")),
                                "last_game": str(stream.get("game", "")),
                            },
                        )
                elif is_live and was_live:
                    previous_stream_id = announcement.get("stream_id")
                    if current_stream_id and previous_stream_id and current_stream_id != previous_stream_id:
                        # A different Twitch stream session began while the bot was offline.
                        # Announce it instead of treating it as a title/category edit.
                        sent_message = await self._send_announcement(announcement, stream)
                        if sent_message is not None:
                            await checkpoint(
                                announcement_key,
                                {
                                    "stream_id": current_stream_id,
                                    "discord_message_id": sent_message.id,
                                    "last_title": str(stream.get("title", "")),
                                    "last_game": str(stream.get("game", "")),
                                },
                            )
                    elif current_stream_id and not previous_stream_id:
                        # Adopt session IDs for legacy records without generating a false alert.
                        await checkpoint(announcement_key, {"stream_id": current_stream_id})
                    else:
                        current_title = str(stream.get("title", ""))
                        previous_title = str(announcement.get("last_title", ""))
                        current_game = str(stream.get("game", ""))
                        previous_game = str(announcement.get("last_game", ""))
                        if current_title != previous_title or current_game != previous_game:
                            if await self._update_announcement_message(announcement, stream):
                                await checkpoint(
                                    announcement_key,
                                    {
                                        "last_title": current_title,
                                        "last_game": current_game,
                                    },
                                )
                elif not is_live and was_live:
                    await checkpoint(
                        announcement_key,
                        {
                            "was_live": False,
                            "stream_id": None,
                            "discord_message_id": None,
                            "last_title": None,
                            "last_game": None,
                        },
                    )

        if updates:
            self._pending_state_updates.update({key: dict(value) for key, value in updates.items()})

            def apply_updates(current):
                count = 0
                for item in current["announcements"]:
                    key = (item.get("guild_id"), item.get("id"))
                    values = updates.get(key)
                    if values is None or (
                        item.get("type"), item.get("source_url"), item.get("channel_id"), item.get("message")
                    ) != expected_identity.get(key):
                        continue  # the announcement may have been deleted and its ID reused
                    item.update(values)
                    count += 1
                return count

            saved, _ = await asyncio.to_thread(store.transaction, apply_updates)
            if not saved:
                logger.error("Could not persist Twitch announcement state updates; retaining them for retry.")
            else:
                for key in updates:
                    self._pending_state_updates.pop(key, None)

    @twitch_task.before_loop
    async def before_twitch_task(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(TwitchCog(bot))
