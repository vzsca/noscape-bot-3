import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.twitch import TwitchCog


def test_twitch_format_message_uses_current_title():
    result = TwitchCog._format_message(
        "Now live: {streamer} - {title} ({game}) {url}",
        {
            "streamer": "streamer",
            "title": "New title",
            "game": "Game",
            "url": "https://www.twitch.tv/streamer",
        },
    )

    assert result == "Now live: streamer - New title (Game) https://www.twitch.tv/streamer"


def test_twitch_announcement_message_is_edited_when_title_changes():
    message = SimpleNamespace(edit=AsyncMock())
    channel = SimpleNamespace(
        guild=SimpleNamespace(id=123),
        fetch_message=AsyncMock(return_value=message),
    )
    bot = SimpleNamespace(get_channel=lambda channel_id: channel)

    cog = TwitchCog.__new__(TwitchCog)
    cog.bot = bot

    announcement = {
        "id": 1,
        "guild_id": 123,
        "channel_id": 456,
        "discord_message_id": 789,
        "message": "Live: {title}",
        "last_title": "Old title",
    }
    stream_data = {
        "streamer": "streamer",
        "title": "New title",
        "game": "Game",
        "url": "https://www.twitch.tv/streamer",
    }

    updated = asyncio.run(cog._update_announcement_message(announcement, stream_data))

    assert updated is True
    message.edit.assert_awaited_once()
    assert message.edit.await_args.kwargs["content"] == "Live: New title"
    assert message.edit.await_args.kwargs["allowed_mentions"].to_dict() == discord.AllowedMentions.none().to_dict()


def test_twitch_announcement_suppresses_mentions_from_external_data():
    sent_message = object()
    channel = SimpleNamespace(
        guild=SimpleNamespace(id=123),
        send=AsyncMock(return_value=sent_message),
    )
    cog = TwitchCog.__new__(TwitchCog)
    cog.bot = SimpleNamespace(get_channel=lambda channel_id: channel)

    result = asyncio.run(
        cog._send_announcement(
            {
                "guild_id": 123,
                "channel_id": 456,
                "message": "Live: {title}",
            },
            {"title": "@everyone"},
        )
    )

    assert result is sent_message
    channel.send.assert_awaited_once()
    assert channel.send.await_args.args == ("Live: @everyone",)
    assert channel.send.await_args.kwargs["allowed_mentions"].to_dict() == discord.AllowedMentions.none().to_dict()


def test_twitch_announcement_message_is_not_edited_without_title_placeholder():
    message = SimpleNamespace(edit=AsyncMock())
    channel = SimpleNamespace(
        guild=SimpleNamespace(id=123),
        fetch_message=AsyncMock(return_value=message),
    )
    bot = SimpleNamespace(get_channel=lambda channel_id: channel

)
    cog = TwitchCog.__new__(TwitchCog)
    cog.bot = bot

    announcement = {
        "id": 1,
        "guild_id": 123,
        "channel_id": 456,
        "discord_message_id": 789,
        "message": "Live now! {url}",
        "last_title": "Old title",
    }

    updated = asyncio.run(
        cog._update_announcement_message(
            announcement,
            {
                "streamer": "streamer",
                "title": "New title",
                "game": "Game",
                "url": "https://www.twitch.tv/streamer",
            },
        )
    )

    assert updated is False
    message.edit.assert_not_awaited()


class _ApiResponse:
    def __init__(self, status, payload=None, error=None):
        self.status = status
        self.payload = payload or {}
        self.error = error

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self):
        if self.error:
            raise self.error
        return self.payload


class _TwitchSession:
    def __init__(self, *, get_status=200, get_error=None, get_payload=None, post_status=200, post_payload=None):
        self.get_status = get_status
        self.get_error = get_error
        self.get_payload = get_payload or {"data": []}
        self.post_status = post_status
        self.post_payload = post_payload or {"access_token": "token", "expires_in": 3600}
        self.get_calls = 0
        self.post_calls = 0

    def get(self, *args, **kwargs):
        self.get_calls += 1
        return _ApiResponse(self.get_status, self.get_payload, self.get_error)

    def post(self, *args, **kwargs):
        self.post_calls += 1
        return _ApiResponse(self.post_status, self.post_payload)


def test_twitch_helix_server_error_sets_backoff_and_skips_followup(monkeypatch):
    import cogs.twitch as twitch_module

    monkeypatch.setattr(
        twitch_module.integration_config,
        "get_twitch_credentials",
        lambda guild_id: ("client-id", "client-secret"),
    )
    cog = TwitchCog.__new__(TwitchCog)
    key = ("client-id", "client-secret")
    cog._tokens = {key: ("token", time.time() + 3600)}
    cog._stream_cache = {}
    cog._backoff_until = {}
    session = _TwitchSession(get_status=503)

    first = asyncio.run(cog._get_streams(session, 123, ["streamer"]))
    second = asyncio.run(cog._get_streams(session, 123, ["streamer"]))

    assert first == {}
    assert second == {}
    assert session.get_calls == 1
    assert cog._backoff_until[key] > time.time()


def test_twitch_helix_transport_failure_sets_backoff(monkeypatch):
    import aiohttp
    import cogs.twitch as twitch_module

    monkeypatch.setattr(
        twitch_module.integration_config,
        "get_twitch_credentials",
        lambda guild_id: ("client-id", "client-secret"),
    )
    cog = TwitchCog.__new__(TwitchCog)
    key = ("client-id", "client-secret")
    cog._tokens = {key: ("token", time.time() + 3600)}
    cog._stream_cache = {}
    cog._backoff_until = {}
    session = _TwitchSession(get_error=aiohttp.ClientConnectionError("private request URL"))

    result = asyncio.run(cog._get_streams(session, 123, ["streamer"]))

    assert result == {}
    assert session.get_calls == 1
    assert cog._backoff_until[key] > time.time()


def test_twitch_auth_server_error_sets_credential_backoff(monkeypatch):
    import cogs.twitch as twitch_module

    monkeypatch.setattr(
        twitch_module.integration_config,
        "get_twitch_credentials",
        lambda guild_id: ("client-id", "client-secret"),
    )
    cog = TwitchCog.__new__(TwitchCog)
    cog._tokens = {}
    cog._backoff_until = {}
    session = _TwitchSession(post_status=503)

    result = asyncio.run(cog._get_access_token(session, 123))

    assert result is None
    assert session.post_calls == 1
    assert cog._backoff_until[("client-id", "client-secret")] > time.time()



def test_twitch_helix_invalid_payload_sets_backoff(monkeypatch):
    import cogs.twitch as twitch_module

    monkeypatch.setattr(
        twitch_module.integration_config,
        "get_twitch_credentials",
        lambda guild_id: ("client-id", "client-secret"),
    )
    cog = TwitchCog.__new__(TwitchCog)
    key = ("client-id", "client-secret")
    cog._tokens = {key: ("token", time.time() + 3600)}
    cog._stream_cache = {}
    cog._backoff_until = {}
    session = _TwitchSession(get_payload={"unexpected": "shape"})

    result = asyncio.run(cog._get_streams(session, 123, ["streamer"]))

    assert result == {}
    assert session.get_calls == 1
    assert cog._backoff_until[key] > time.time()


def test_twitch_auth_invalid_payload_sets_backoff(monkeypatch):
    import cogs.twitch as twitch_module

    monkeypatch.setattr(
        twitch_module.integration_config,
        "get_twitch_credentials",
        lambda guild_id: ("client-id", "client-secret"),
    )
    cog = TwitchCog.__new__(TwitchCog)
    cog._tokens = {}
    cog._backoff_until = {}
    session = _TwitchSession(post_payload=["unexpected", "shape"])

    result = asyncio.run(cog._get_access_token(session, 123))

    assert result is None
    assert session.post_calls == 1
    assert cog._backoff_until[("client-id", "client-secret")] > time.time()
