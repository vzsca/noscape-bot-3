"""Concurrency, deduplication and resilience of YouTube polling."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from cogs import youtube as youtube_module
from cogs.youtube import YouTubeCog

def make_cog():
    cog = YouTubeCog.__new__(YouTubeCog)
    cog._channel_cache = {}
    cog._latest_cache = {}
    cog._backoff_until = {}
    cog._session = SimpleNamespace(closed=False)
    cog.bot = SimpleNamespace(get_channel=lambda cid: SimpleNamespace(guild=SimpleNamespace(id=7), send=AsyncMock()))
    return cog

def row(i, guild=7, **extra):
    base = {"id": i, "guild_id": guild, "type": "youtube", "channel_id": 9,
            "source_url": "https://www.youtube.com/@creator", "message": "{title}", "last_video_id": "old"}
    base.update(extra)
    return base

def run(monkeypatch, cog, rows):
    saved = {}
    monkeypatch.setattr(youtube_module.store, "load", lambda: {"announcements": [dict(r) for r in rows]})
    def transaction(mutator):
        data = {"announcements": [dict(r) for r in rows]}
        mutator(data)
        saved["data"] = data
        return True, None
    monkeypatch.setattr(youtube_module.store, "transaction", transaction)
    monkeypatch.setattr(youtube_module.integration_config, "get_youtube_api_key", lambda g: "api-key-123")
    asyncio.run(YouTubeCog.youtube_task.coro(cog))
    return saved.get("data")

def test_same_handle_is_resolved_once_for_many_announcements(monkeypatch):
    cog = make_cog()
    cog._resolve_channel_id = AsyncMock(return_value="UC1")
    cog._get_latest_video = AsyncMock(return_value={"video_id": "new", "title": "t", "channel": "c", "url": "u"})
    data = run(monkeypatch, cog, [row(1), row(2), row(3)])
    assert cog._resolve_channel_id.await_count == 1
    assert cog._get_latest_video.await_count == 1
    assert all(item["last_video_id"] == "new" and item["youtube_channel_id"] == "UC1" for item in data["announcements"])

def test_lookups_run_concurrently_but_are_bounded(monkeypatch):
    cog = make_cog()
    state = {"now": 0, "peak": 0}
    async def slow_video(session, key, channel_id):
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        await asyncio.sleep(0.01)
        state["now"] -= 1
        return {"video_id": "new", "title": "t", "channel": "c", "url": "u"}
    cog._get_latest_video = slow_video
    run(monkeypatch, cog, [row(i, youtube_channel_id=f"UC{i}") for i in range(1, 13)])
    assert 1 < state["peak"] <= youtube_module.MAX_CONCURRENT_API_CALLS

def test_one_failing_channel_does_not_block_the_others(monkeypatch):
    cog = make_cog()
    async def video(session, key, channel_id):
        if channel_id == "UC1":
            raise RuntimeError("boom")
        return {"video_id": "new", "title": "t", "channel": "c", "url": "u"}
    cog._get_latest_video = video
    data = run(monkeypatch, cog, [row(1, youtube_channel_id="UC1"), row(2, youtube_channel_id="UC2")])
    by_id = {item["id"]: item for item in data["announcements"]}
    assert by_id[1]["last_video_id"] == "old"
    assert by_id[2]["last_video_id"] == "new"

def test_polling_loop_survives_unexpected_errors(monkeypatch):
    cog = make_cog()
    def broken():
        raise RuntimeError("corrupt store")
    monkeypatch.setattr(youtube_module.store, "load", broken)
    asyncio.run(YouTubeCog.youtube_task.coro(cog))

def test_channel_resolution_propagates_cancellation(monkeypatch):
    cog = make_cog()
    cog._resolve_channel_id = AsyncMock(side_effect=asyncio.CancelledError())
    monkeypatch.setattr(youtube_module.store, "load", lambda: {"announcements": [row(1)]})
    monkeypatch.setattr(youtube_module.integration_config, "get_youtube_api_key", lambda guild_id: "api-key-123")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cog._poll_youtube_announcements())

def test_latest_video_lookup_propagates_cancellation(monkeypatch):
    cog = make_cog()
    cog._get_latest_video = AsyncMock(side_effect=asyncio.CancelledError())
    monkeypatch.setattr(youtube_module.store, "load", lambda: {"announcements": [row(1, youtube_channel_id="UC1")]})
    monkeypatch.setattr(youtube_module.integration_config, "get_youtube_api_key", lambda guild_id: "api-key-123")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cog._poll_youtube_announcements())
