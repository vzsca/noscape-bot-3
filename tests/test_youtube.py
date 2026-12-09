import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import discord

from cogs.youtube import YouTubeCog


def test_latest_video_lookup_cache_is_shared_by_api_key_and_channel():
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog._channel_cache = {}
    cog._latest_cache = {}
    cog._backoff_until = {}

    cog._get_uploads_playlist = AsyncMock(return_value="UU123")
    cog._api_get = AsyncMock(
        return_value=(
            {
                "items": [
                    {
                        "contentDetails": {"videoId": "video123"},
                        "snippet": {"channelTitle": "Creator", "title": "Video"},
                    }
                ]
            },
            200,
        )
    )

    session = SimpleNamespace()
    first = asyncio.run(cog._get_recent_videos(session, "API_KEY", "UC123"))
    second = asyncio.run(cog._get_recent_videos(session, "API_KEY", "UC123"))

    assert first == second
    cog._get_uploads_playlist.assert_awaited_once_with(session, "API_KEY", "UC123")
    cog._api_get.assert_awaited_once()


def test_youtube_announcement_suppresses_mentions_from_external_data():
    channel = SimpleNamespace(
        guild=SimpleNamespace(id=123),
        send=AsyncMock(),
    )
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog.bot = SimpleNamespace(get_channel=lambda channel_id: channel)

    result = asyncio.run(
        cog._send_announcement(
            {
                "guild_id": 123,
                "channel_id": 456,
                "message": "New video: {title}",
            },
            {"title": "@everyone"},
        )
    )

    assert result is True
    channel.send.assert_awaited_once()
    assert channel.send.await_args.args == ("New video: @everyone",)
    assert channel.send.await_args.kwargs["allowed_mentions"].to_dict() == discord.AllowedMentions.none().to_dict()


def test_youtube_poll_fetches_same_channel_once_for_multiple_guilds(monkeypatch):
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog._channel_cache = {}
    cog._latest_cache = {}
    cog._backoff_until = {}

    announcements = [
        {
            "id": 1,
            "guild_id": 100,
            "type": "youtube",
            "source_url": "https://www.youtube.com/@creator",
            "youtube_channel_id": "UC123",
            "last_video_id": "old",
            "channel_id": 1001,
            "message": "New: {title}",
        },
        {
            "id": 2,
            "guild_id": 200,
            "type": "youtube",
            "source_url": "https://www.youtube.com/@creator",
            "youtube_channel_id": "UC123",
            "last_video_id": "old",
            "channel_id": 2001,
            "message": "New: {title}",
        },
    ]

    session = SimpleNamespace()
    monkeypatch.setattr(
        "cogs.youtube.store.load",
        lambda: {"announcements": announcements},
    )
    monkeypatch.setattr(
        "cogs.youtube.integration_config.get_youtube_api_key",
        lambda guild_id: "API_KEY",
    )
    monkeypatch.setattr(cog, "_get_session", AsyncMock(return_value=session))
    monkeypatch.setattr(
        cog,
        "_get_recent_videos",
        AsyncMock(
            return_value=[{
                "video_id": "new",
                "channel": "Creator",
                "title": "New video",
                "url": "https://www.youtube.com/watch?v=new",
            }]
        ),
    )
    monkeypatch.setattr(cog, "_send_announcement", AsyncMock(return_value=True))
    transaction_calls = []

    def transaction(mutator):
        transaction_calls.append(True)
        return True, mutator({"announcements": announcements})

    monkeypatch.setattr("cogs.youtube.store.transaction", transaction)

    asyncio.run(cog._poll_youtube_announcements())

    cog._get_recent_videos.assert_awaited_once_with(
        session,
        "API_KEY",
        "UC123",
    )
    assert cog._send_announcement.await_count == 2
    assert transaction_calls == [True, True]



def test_stale_poll_does_not_update_replacement_with_reused_id(monkeypatch):
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog._channel_cache = {}
    cog._latest_cache = {}
    cog._backoff_until = {}
    announcement = {
        "id": 1,
        "guild_id": 100,
        "type": "youtube",
        "source_url": "https://www.youtube.com/@creator",
        "youtube_channel_id": "UC123",
        "last_video_id": "old",
        "channel_id": 1001,
        "message": "New: {title}",
    }
    monkeypatch.setattr(
        "cogs.youtube.store.load",
        lambda: {"announcements": [dict(announcement)]},
    )
    monkeypatch.setattr(
        "cogs.youtube.integration_config.get_youtube_api_key",
        lambda guild_id: "API_KEY",
    )
    monkeypatch.setattr(cog, "_get_session", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(
        cog,
        "_get_recent_videos",
        AsyncMock(return_value=[{
            "video_id": "new",
            "channel": "Creator",
            "title": "New video",
            "url": "https://www.youtube.com/watch?v=new",
        }]),
    )
    monkeypatch.setattr(cog, "_send_announcement", AsyncMock(return_value=True))
    saved = {}

    def transaction(mutator):
        replacement = dict(announcement, source_url="https://www.youtube.com/@replacement")
        current = {"announcements": [replacement]}
        mutator(current)
        saved["item"] = current["announcements"][0]
        return True, None

    monkeypatch.setattr("cogs.youtube.store.transaction", transaction)
    asyncio.run(cog._poll_youtube_announcements())

    assert saved["item"]["source_url"] == "https://www.youtube.com/@replacement"
    assert saved["item"]["last_video_id"] == "old"



def _youtube_poll_fixture(monkeypatch, persisted, video):
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog._channel_cache = {}
    cog._latest_cache = {}
    cog._backoff_until = {}
    monkeypatch.setattr(
        "cogs.youtube.store.load",
        lambda: {"announcements": [dict(item) for item in persisted]},
    )
    def transaction(mutator):
        data = {"announcements": [dict(item) for item in persisted]}
        result = mutator(data)
        persisted[:] = data["announcements"]
        return True, result
    monkeypatch.setattr("cogs.youtube.store.transaction", transaction)
    monkeypatch.setattr(
        "cogs.youtube.integration_config.get_youtube_api_key",
        lambda guild_id: "API_KEY",
    )
    monkeypatch.setattr(cog, "_get_session", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(cog, "_get_recent_videos", AsyncMock(return_value=[video] if video else None))
    return cog


def _youtube_announcement(**overrides):
    item = {
        "id": 1,
        "guild_id": 100,
        "type": "youtube",
        "source_url": "https://www.youtube.com/@creator",
        "youtube_channel_id": "UC123",
        "last_video_id": "previous",
        "channel_id": 1001,
        "message": "New: {title}",
    }
    item.update(overrides)
    return item


def test_first_observed_video_is_baselined_without_announcement(monkeypatch):
    persisted = [_youtube_announcement(last_video_id=None)]
    video = {
        "video_id": "current",
        "channel": "Creator",
        "title": "Current video",
        "url": "https://www.youtube.com/watch?v=current",
    }
    cog = _youtube_poll_fixture(monkeypatch, persisted, video)
    cog._send_announcement = AsyncMock(return_value=True)

    asyncio.run(cog._poll_youtube_announcements())

    cog._send_announcement.assert_not_awaited()
    assert persisted[0]["last_video_id"] == "current"


def test_api_lookup_failure_does_not_mark_video_as_seen(monkeypatch):
    persisted = [_youtube_announcement()]
    cog = _youtube_poll_fixture(monkeypatch, persisted, None)
    cog._send_announcement = AsyncMock(return_value=True)

    asyncio.run(cog._poll_youtube_announcements())

    cog._send_announcement.assert_not_awaited()
    assert persisted[0]["last_video_id"] == "previous"


def test_persisted_video_id_prevents_duplicate_after_restart(monkeypatch):
    persisted = [_youtube_announcement()]
    video = {
        "video_id": "new-video",
        "channel": "Creator",
        "title": "New video",
        "url": "https://www.youtube.com/watch?v=new-video",
    }
    sends = []

    for _ in range(2):
        cog = _youtube_poll_fixture(monkeypatch, persisted, video)
        async def send(item, data):
            sends.append(data["video_id"])
            return True
        cog._send_announcement = AsyncMock(side_effect=send)
        asyncio.run(cog._poll_youtube_announcements())

    assert sends == ["new-video"]
    assert persisted[0]["last_video_id"] == "new-video"


def test_failed_discord_send_does_not_advance_last_video_id(monkeypatch):
    persisted = [_youtube_announcement()]
    video = {
        "video_id": "new-video",
        "channel": "Creator",
        "title": "New video",
        "url": "https://www.youtube.com/watch?v=new-video",
    }
    cog = _youtube_poll_fixture(monkeypatch, persisted, video)
    cog._send_announcement = AsyncMock(return_value=False)

    asyncio.run(cog._poll_youtube_announcements())

    cog._send_announcement.assert_awaited_once()
    assert persisted[0]["last_video_id"] == "previous"



class _ApiResponse:
    def __init__(self, status, payload=None):
        self.status = status
        self.payload = payload or {}

    async def json(self):
        return self.payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _ApiSession:
    def __init__(self, status=200, payload=None, error=None):
        self.status = status
        self.payload = payload or {}
        self.error = error
        self.calls = 0

    def get(self, url, params=None):
        self.calls += 1
        if self.error:
            raise self.error
        return _ApiResponse(self.status, self.payload)


def test_youtube_rate_limit_sets_backoff_and_skips_followup_requests():
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog._backoff_until = {}
    session = _ApiSession(status=429)

    first = asyncio.run(cog._api_get(session, "API_KEY", "youtube/v3/channels", {}))
    second = asyncio.run(cog._api_get(session, "API_KEY", "youtube/v3/channels", {}))

    assert first == (None, 429)
    assert second == (None, 429)
    assert session.calls == 1
    assert cog._backoff_until["API_KEY"] > 0


def test_youtube_quota_forbidden_response_uses_same_backoff():
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog._backoff_until = {}
    session = _ApiSession(status=403)

    result = asyncio.run(cog._api_get(session, "API_KEY", "youtube/v3/search", {}))

    assert result == (None, 403)
    assert cog._backoff_until["API_KEY"] > 0
    assert session.calls == 1


def test_youtube_transport_failure_sets_backoff():
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog._backoff_until = {}
    session = _ApiSession(error=aiohttp.ClientConnectionError("temporary network failure"))

    result = asyncio.run(cog._api_get(session, "API_KEY", "youtube/v3/channels", {}))

    assert result == (None, None)
    assert cog._backoff_until["API_KEY"] > 0
    assert session.calls == 1


def test_youtube_server_error_sets_backoff_and_skips_followup_requests():
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog._backoff_until = {}
    session = _ApiSession(status=503)

    first = asyncio.run(cog._api_get(session, "API_KEY", "youtube/v3/channels", {}))
    second = asyncio.run(cog._api_get(session, "API_KEY", "youtube/v3/channels", {}))

    assert first == (None, 503)
    assert second == (None, 429)
    assert session.calls == 1
    assert cog._backoff_until["API_KEY"] > 0


def test_stale_youtube_poll_does_not_persist_after_message_template_edit(monkeypatch):
    persisted = [_youtube_announcement(message="Old: {title}")]
    video = {
        "video_id": "new-video",
        "channel": "Creator",
        "title": "New video",
        "url": "https://www.youtube.com/watch?v=new-video",
    }
    cog = YouTubeCog.__new__(YouTubeCog)
    cog.bot = SimpleNamespace()
    cog._channel_cache = {}
    cog._latest_cache = {}
    cog._backoff_until = {}
    monkeypatch.setattr(
        "cogs.youtube.store.load",
        lambda: {"announcements": [dict(persisted[0])]},
    )
    monkeypatch.setattr(
        "cogs.youtube.integration_config.get_youtube_api_key",
        lambda guild_id: "API_KEY",
    )
    monkeypatch.setattr(cog, "_get_session", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(cog, "_get_recent_videos", AsyncMock(return_value=[video] if video else None))
    cog._send_announcement = AsyncMock(return_value=True)
    saved = {}

    def transaction(mutator):
        current = {"announcements": [dict(persisted[0], message="Updated: {title}")]}
        mutator(current)
        saved["item"] = current["announcements"][0]
        return True, None

    monkeypatch.setattr("cogs.youtube.store.transaction", transaction)
    asyncio.run(cog._poll_youtube_announcements())

    cog._send_announcement.assert_awaited_once()
    assert saved["item"]["message"] == "Updated: {title}"
    assert saved["item"]["last_video_id"] == "previous"


def test_successful_youtube_send_with_failed_persistence_is_retried(monkeypatch):
    persisted = [_youtube_announcement()]
    video = {
        "video_id": "new-video",
        "channel": "Creator",
        "title": "New video",
        "url": "https://www.youtube.com/watch?v=new-video",
    }
    cog = _youtube_poll_fixture(monkeypatch, persisted, video)
    sends = []

    async def send(item, data):
        sends.append(data["video_id"])
        return True

    cog._send_announcement = AsyncMock(side_effect=send)
    monkeypatch.setattr("cogs.youtube.store.transaction", lambda mutator: (False, None))

    for _ in range(2):
        asyncio.run(cog._poll_youtube_announcements())

    assert sends == ["new-video"]
    assert persisted[0]["last_video_id"] == "previous"
    assert cog._pending_state_updates[(100, 1)]["last_video_id"] == "new-video"
