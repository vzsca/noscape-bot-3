"""Polling exception logs must not disclose credential-bearing URLs or values."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cogs import youtube as youtube_module
from cogs.youtube import YouTubeCog


@pytest.mark.parametrize("failure_stage", ["channel_resolution", "latest_video"])
def test_youtube_polling_does_not_log_exception_messages(monkeypatch, caplog, failure_stage):
    secret = "private-youtube-api-key"
    announcement = {
        "id": 1,
        "guild_id": 10,
        "type": "youtube",
        "channel_id": 100,
        "source_url": "https://www.youtube.com/@creator",
        "message": "New: {title}",
        "last_video_id": "previous",
    }
    if failure_stage == "latest_video":
        announcement["youtube_channel_id"] = "UC123"

    cog = YouTubeCog.__new__(YouTubeCog)
    cog._channel_cache = {}
    cog._latest_cache = {}
    cog._backoff_until = {}
    monkeypatch.setattr(
        youtube_module.store,
        "load",
        lambda: {"announcements": [dict(announcement)]},
    )
    monkeypatch.setattr(
        youtube_module.integration_config,
        "get_youtube_api_key",
        lambda guild_id: secret,
    )
    monkeypatch.setattr(cog, "_get_session", AsyncMock(return_value=SimpleNamespace()))
    failure = RuntimeError(f"request failed for https://youtube.googleapis.com/?key={secret}")
    if failure_stage == "channel_resolution":
        cog._resolve_channel_id = AsyncMock(side_effect=failure)
    else:
        cog._get_recent_videos = AsyncMock(side_effect=failure)

    with caplog.at_level(logging.WARNING, logger="noscape-bot-3"):
        asyncio.run(cog._poll_youtube_announcements())

    assert secret not in caplog.text
    assert "RuntimeError" in caplog.text
