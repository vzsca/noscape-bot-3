"""YouTube integration with guild-safe credentials and bounded API caching."""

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
YOUTUBE_API_URL = "https://youtube.googleapis.com"
POLL_INTERVAL_SECONDS = 120
CHANNEL_CACHE_TTL = 86400
LATEST_CACHE_TTL = 90
BACKOFF_SECONDS = 120
MAX_CONCURRENT_API_CALLS = 5
MAX_CATCHUP_VIDEOS = 10


class YouTubeCog(commands.Cog, name="YouTube"):
    def __init__(self, bot):
        self.bot = bot
        # Cache channel/playlist resolution by API key so the same API project can
        # reuse the result across every guild using that key.
        self._channel_cache = {}
        # Cache the latest video by API key + channel ID so cross-guild
        # announcements never trigger one API request per guild.
        self._latest_cache = {}
        self._backoff_until = {}
        # Retry state persistence without repeating a Discord send in this process.
        self._pending_state_updates = {}
        self._session = None
        self.youtube_task.start()

    def cog_unload(self):
        self.youtube_task.cancel()
        if self._session and not self._session.closed:
            asyncio.create_task(self._session.close())
        self._session = None

    def _prune_caches(self):
        now = time.time()
        self._channel_cache = {
            key: value
            for key, value in self._channel_cache.items()
            if now - value[1] < CHANNEL_CACHE_TTL
        }
        self._latest_cache = {
            key: value
            for key, value in self._latest_cache.items()
            if now - value[1] < LATEST_CACHE_TTL
        }
        self._backoff_until = {key: value for key, value in self._backoff_until.items() if now < value}

    async def _get_session(self):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._session

    @staticmethod
    def _extract_identifier(url):
        try:
            p = urlparse(url.strip())
            if p.scheme not in {"http", "https"}:
                return None
            if p.username is not None or p.password is not None or p.port not in {None, 80, 443}:
                return None
            if p.hostname not in {
                "youtube.com",
                "www.youtube.com",
                "m.youtube.com",
            }:
                return None
            path = p.path.strip("/")
            if path.startswith("channel/"):
                value = path[8:].split("/")[0]
                return ("channel_id", value) if value.startswith("UC") else None
            if path.startswith("@"):
                value = path.split("/")[0]
                return ("handle", value) if len(value) > 1 else None
            if path.startswith(("c/", "user/")):
                value = path.split("/", 1)[1].split("/")[0]
                return ("custom", value) if value else None
        except ValueError:
            pass
        return None

    async def _api_get(self, session, api_key, endpoint, params):
        if not api_key:
            return None, None
        if time.time() < self._backoff_until.get(api_key, 0):
            return None, 429
        try:
            async with session.get(
                f"{YOUTUBE_API_URL}/{endpoint}",
                params={**params, "key": api_key},
            ) as response:
                if response.status != 200:
                    if response.status in {403, 408, 429} or 500 <= response.status < 600:
                        self._backoff_until[api_key] = time.time() + BACKOFF_SECONDS
                        logger.warning("YouTube API returned HTTP %s; backing off.", response.status)
                    return None, response.status
                return await response.json(), 200
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            # YouTube API keys are query parameters; exception text may contain the full URL.
            self._backoff_until[api_key] = time.time() + BACKOFF_SECONDS
            logger.warning("YouTube API request failed (%s); backing off.", type(exc).__name__)
            return None, None

    async def _resolve_channel_id(self, session, api_key, source_url):
        identifier = self._extract_identifier(source_url)
        if not identifier:
            return None
        kind, value = identifier
        if kind == "channel_id":
            return value

        cache_key = (api_key, f"{kind}:{value}")
        cached = self._channel_cache.get(cache_key)
        if cached and time.time() - cached[1] < CHANNEL_CACHE_TTL:
            return cached[0]

        if kind == "handle":
            data, status = await self._api_get(
                session,
                api_key,
                "youtube/v3/channels",
                {"part": "id", "forHandle": value},
            )
        else:
            data, status = await self._api_get(
                session,
                api_key,
                "youtube/v3/search",
                {
                    "part": "snippet",
                    "q": value,
                    "type": "channel",
                    "maxResults": 5,
                },
            )
        if status != 200 or not data or not data.get("items"):
            return None

        items = data["items"]
        if kind == "handle":
            channel_id = items[0].get("id")
        else:
            exact = next(
                (
                    item
                    for item in items
                    if item.get("snippet", {}).get("title", "").casefold() == value.casefold()
                ),
                items[0],
            )
            channel_id = exact.get("snippet", {}).get("channelId")

        if channel_id:
            self._channel_cache[cache_key] = (channel_id, time.time())
        return channel_id

    async def _get_uploads_playlist(self, session, api_key, channel_id):
        cache_key = (api_key, "playlist:" + channel_id)
        cached = self._channel_cache.get(cache_key)
        if cached and time.time() - cached[1] < CHANNEL_CACHE_TTL:
            return cached[0]

        data, status = await self._api_get(
            session,
            api_key,
            "youtube/v3/channels",
            {"part": "contentDetails", "id": channel_id},
        )
        if status != 200 or not data or not data.get("items"):
            return None

        playlist_id = (
            data["items"][0]
            .get("contentDetails", {})
            .get("relatedPlaylists", {})
            .get("uploads")
        )
        if playlist_id:
            self._channel_cache[cache_key] = (playlist_id, time.time())
        return playlist_id

    async def _get_recent_videos(self, session, api_key, channel_id):
        """Return up to MAX_CATCHUP_VIDEOS uploads, newest first."""
        cache_key = (api_key, channel_id)
        cached = self._latest_cache.get(cache_key)
        if cached and time.time() - cached[1] < LATEST_CACHE_TTL:
            return cached[0]

        playlist_id = await self._get_uploads_playlist(session, api_key, channel_id)
        if not playlist_id:
            return None

        data, status = await self._api_get(
            session,
            api_key,
            "youtube/v3/playlistItems",
            {
                "part": "snippet,contentDetails",
                "playlistId": playlist_id,
                "maxResults": MAX_CATCHUP_VIDEOS,
            },
        )
        if status != 200 or not data or not data.get("items"):
            return None

        videos = []
        for item in data["items"]:
            video_id = item.get("contentDetails", {}).get("videoId")
            if not video_id:
                continue
            snippet = item.get("snippet", {})
            videos.append({
                "video_id": video_id,
                "channel": snippet.get("channelTitle", ""),
                "title": snippet.get("title", ""),
                "url": f"https://www.youtube.com/watch?v={video_id}",
            })

        if not videos:
            return None
        self._latest_cache[cache_key] = (videos, time.time())
        return videos

    @staticmethod
    def _format_message(message, data):
        for key in ("channel", "title", "url"):
            message = message.replace("{" + key + "}", str(data.get(key, "")))
        return message[:2000]

    async def _send_announcement(self, announcement, video_data):
        channel_id = announcement.get("channel_id")
        guild_id = announcement.get("guild_id")
        message = announcement.get("message")
        if not channel_id or not guild_id or not message:
            return False

        channel = await resolve_guild_channel(self.bot, guild_id, channel_id)
        if channel is None:
            return False

        try:
            await channel.send(
                self._format_message(message, video_data),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True
        except discord.Forbidden:
            logger.warning("Missing permission to send YouTube announcement (guild=%s, channel=%s).", guild_id, channel_id)
            return False
        except discord.NotFound:
            logger.warning("YouTube announcement channel disappeared (guild=%s, channel=%s).", guild_id, channel_id)
            return False
        except discord.HTTPException:
            logger.warning("Discord rejected YouTube announcement (guild=%s, channel=%s).", guild_id, channel_id)
            return False

    async def test_announcement(self, announcement):
        identifier = self._extract_identifier(announcement.get("source_url", ""))
        if not identifier:
            return False
        _, value = identifier
        return await self._send_announcement(
            announcement,
            {
                "channel": value,
                "title": "Test video",
                "url": announcement.get("source_url", ""),
            },
        )

    async def _poll_youtube_announcements(self):
        self._prune_caches()
        data = await asyncio.to_thread(store.load)
        announcements = [
            announcement
            for announcement in data["announcements"]
            if announcement.get("type") == "youtube" and announcement.get("guild_id")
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
        channel_checks = {}
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_API_CALLS)

        async def limited(coro):
            async with semaphore:
                return await coro

        pending = []
        resolve_keys = {}
        for announcement in announcements:
            guild_id = int(announcement["guild_id"])
            if (guild_id, announcement.get("id")) in updates:
                continue  # retry persistence first; do not repeat an already-sent announcement
            api_key = await asyncio.to_thread(integration_config.get_youtube_api_key, guild_id)
            if not api_key:
                continue
            source = announcement.get("source_url", "")
            if not source:
                continue
            pending.append((announcement, guild_id, api_key, source))
            if not announcement.get("youtube_channel_id"):
                resolve_keys.setdefault((api_key, source), None)

        keys = list(resolve_keys)
        resolved = await asyncio.gather(
            *(limited(self._resolve_channel_id(session, api_key, source)) for api_key, source in keys),
            return_exceptions=True,
        )
        for key, value in zip(keys, resolved, strict=True):
            if isinstance(value, asyncio.CancelledError):
                raise value
            if isinstance(value, Exception):
                logger.warning("YouTube channel resolution failed (%s).", type(value).__name__)
                value = None
            resolve_keys[key] = value

        for announcement, guild_id, api_key, source in pending:
            channel_id = announcement.get("youtube_channel_id")
            if not channel_id:
                channel_id = resolve_keys.get((api_key, source))
                if not channel_id:
                    continue
                announcement_key = (guild_id, announcement.get("id"))
                updates.setdefault(announcement_key, {})["youtube_channel_id"] = channel_id
                announcement["youtube_channel_id"] = channel_id
            channel_checks.setdefault((api_key, channel_id), []).append(announcement)

        check_keys = list(channel_checks)
        videos = await asyncio.gather(
            *(limited(self._get_recent_videos(session, api_key, channel_id)) for api_key, channel_id in check_keys),
            return_exceptions=True,
        )
        for cache_key, video in zip(check_keys, videos, strict=True):
            if isinstance(video, asyncio.CancelledError):
                raise video
            if isinstance(video, Exception):
                logger.warning("YouTube latest-video lookup failed (%s).", type(video).__name__)
                continue
            if not video:
                continue

            # YouTube returns playlist items newest-first. Keep that order for
            # marker lookup, then publish unseen uploads oldest-first.
            for announcement in channel_checks[cache_key]:
                announcement_key = (
                    int(announcement["guild_id"]),
                    announcement.get("id"),
                )
                async with operation_lock(self.bot, announcement_key[0], announcement_key[1]):
                    if not await is_current_announcement(announcement):
                        continue  # deletion or replacement won the race; do not deliver stale data
                    previous_video_id = announcement.get("last_video_id")
                    if previous_video_id is None:
                        updates.setdefault(announcement_key, {})["last_video_id"] = video[0]["video_id"]
                        continue

                    marker_index = next(
                        (
                            index
                            for index, item in enumerate(video)
                            if item["video_id"] == previous_video_id
                        ),
                        None,
                    )
                    if marker_index is None:
                        # The marker fell outside the bounded window. Catch up the
                        # newest N uploads rather than flooding a channel without limit.
                        unseen = list(reversed(video))
                        logger.warning(
                            "YouTube catch-up window exceeded for guild %s; processing at most %s recent uploads.",
                            announcement["guild_id"],
                            MAX_CATCHUP_VIDEOS,
                        )
                    else:
                        unseen = list(reversed(video[:marker_index]))

                    for item in unseen:
                        if not await self._send_announcement(announcement, item):
                            break

                        # Commit each successful delivery immediately. A process crash
                        # later in a catch-up batch then only risks the current send,
                        # not every earlier upload in that batch.
                        progress = dict(updates.get(announcement_key, {}))
                        progress["last_video_id"] = item["video_id"]

                        def apply_progress(current):
                            for stored in current["announcements"]:
                                key = (stored.get("guild_id"), stored.get("id"))
                                if key == announcement_key and (
                                    stored.get("type"),
                                    stored.get("source_url"),
                                    stored.get("channel_id"),
                                    stored.get("message"),
                                ) == expected_identity.get(key):
                                    stored.update(progress)
                                    return True
                            return False

                        saved, _ = await asyncio.to_thread(store.transaction, apply_progress)
                        if not saved:
                            # Keep the acknowledged send in memory and retry only the
                            # state write next cycle; do not send further uploads yet.
                            self._pending_state_updates[announcement_key] = progress
                            updates.pop(announcement_key, None)
                            logger.error(
                                "Could not persist YouTube delivery progress for guild %s, announcement %s; retaining it for retry.",
                                announcement["guild_id"],
                                announcement.get("id"),
                            )
                            break

                        self._pending_state_updates.pop(announcement_key, None)
                        updates.pop(announcement_key, None)
                        announcement["last_video_id"] = item["video_id"]

        if updates:
            self._pending_state_updates.update({key: dict(value) for key, value in updates.items()})

            def apply_updates(current):
                count = 0
                for item in current["announcements"]:
                    key = (item.get("guild_id"), item.get("id"))
                    fields = updates.get(key)
                    if fields and (
                        item.get("type"), item.get("source_url"), item.get("channel_id"), item.get("message")
                    ) == expected_identity.get(key):
                        item.update(fields)
                        count += 1
                return count

            saved, _ = await asyncio.to_thread(store.transaction, apply_updates)
            if not saved:
                logger.error("Could not persist YouTube announcement state updates; retaining them for retry.")
            else:
                for key in updates:
                    self._pending_state_updates.pop(key, None)

    @tasks.loop(seconds=POLL_INTERVAL_SECONDS)
    async def youtube_task(self):
        try:
            await self._poll_youtube_announcements()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unexpected YouTube polling failure; the next cycle will retry.")

    @youtube_task.before_loop
    async def before_youtube_task(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(YouTubeCog(bot))
