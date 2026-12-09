"""Ensure external API request failures never disclose credential-bearing URLs."""

import asyncio

import aiohttp

from cogs.twitch import TwitchCog
from cogs.youtube import YouTubeCog


class FailedRequest:
    def __init__(self, secret):
        self.secret = secret

    async def __aenter__(self):
        raise aiohttp.ClientError(
            f"request failed for https://example.invalid/api?key={self.secret}"
        )

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class FailedSession:
    def __init__(self, secret):
        self.secret = secret

    def get(self, *args, **kwargs):
        return FailedRequest(self.secret)

    def post(self, *args, **kwargs):
        return FailedRequest(self.secret)


def test_youtube_api_error_log_does_not_expose_query_api_key(caplog):
    secret = "youtube-private-api-key"
    cog = YouTubeCog.__new__(YouTubeCog)
    cog._backoff_until = {}

    result = asyncio.run(
        cog._api_get(
            FailedSession(secret),
            secret,
            "youtube/v3/channels",
            {"part": "id"},
        )
    )

    assert result == (None, None)
    assert secret not in caplog.text
    assert "ClientError" in caplog.text


def test_twitch_auth_error_log_does_not_expose_client_secret(monkeypatch, caplog):
    secret = "twitch-private-client-secret"
    monkeypatch.setattr(
        "cogs.twitch.integration_config.get_twitch_credentials",
        lambda guild_id: ("twitch-client-id", secret),
    )
    cog = TwitchCog.__new__(TwitchCog)
    cog._tokens = {}
    cog._backoff_until = {}

    result = asyncio.run(cog._get_access_token(FailedSession(secret), 123))

    assert result is None
    assert secret not in caplog.text
    assert "ClientError" in caplog.text
