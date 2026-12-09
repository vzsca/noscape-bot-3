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
    cog._pending_state_updates = {}
    cog._session = SimpleNamespace(closed=False)
    return cog


def row(announcement_id, **extra):
    announcement = {
        "id": announcement_id,
        "guild_id": 7,
        "type": "youtube",
        "channel_id": 9,
        "source_url": "https://www.youtube.com/@creator",
        "message": "{title}",
        "last_video_id": None,
    }
    announcement.update(extra)
    return announcement


def run_poll(monkeypatch, cog, announcements):
    saved = {}
    persisted = [dict(item) for item in announcements]
    monkeypatch.setattr(
        youtube_module.store,
        "load",
        lambda: {"announcements": [dict(item) for item in persisted]},
    )

    def transaction(mutator):
        data = {"announcements": [dict(item) for item in persisted]}
        mutator(data)
        persisted[:] = data["announcements"]
        saved["data"] = {"announcements": [dict(item) for item in persisted]}
        return True, None

    monkeypatch.setattr(youtube_module.store, "transaction", transaction)
    monkeypatch.setattr(
        youtube_module.integration_config,
        "get_youtube_api_key",
        lambda guild_id: "api-key-123",
    )
    asyncio.run(YouTubeCog.youtube_task.coro(cog))
    return saved.get("data")


def test_same_source_is_resolved_and_fetched_once(monkeypatch):
    cog = make_cog()
    cog._resolve_channel_id = AsyncMock(return_value="UC1")
    cog._get_recent_videos = AsyncMock(
        return_value=[{
            "video_id": "new",
            "title": "Title",
            "channel": "Creator",
            "url": "https://youtu.be/new",
        }]
    )
    data = run_poll(monkeypatch, cog, [row(1), row(2), row(3)])
    cog._resolve_channel_id.assert_awaited_once()
    cog._get_recent_videos.assert_awaited_once()
    assert all(item["youtube_channel_id"] == "UC1" for item in data["announcements"])
    assert all(item["last_video_id"] == "new" for item in data["announcements"])


def test_latest_video_lookups_are_concurrent_and_bounded(monkeypatch):
    cog = make_cog()
    state = {"active": 0, "peak": 0}

    async def slow_video(session, api_key, channel_id):
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        await asyncio.sleep(0.01)
        state["active"] -= 1
        return [{
            "video_id": channel_id,
            "title": "Title",
            "channel": "Creator",
            "url": "https://youtu.be/new",
        }]

    cog._get_recent_videos = slow_video
    rows = [row(i, youtube_channel_id=f"UC{i}") for i in range(12)]
    run_poll(monkeypatch, cog, rows)
    assert 1 < state["peak"] <= youtube_module.MAX_CONCURRENT_API_CALLS


def test_one_channel_failure_does_not_block_other_channels(monkeypatch):
    cog = make_cog()

    async def fetch_video(session, api_key, channel_id):
        if channel_id == "UC1":
            raise RuntimeError("temporary API failure")
        return [{
            "video_id": "new",
            "title": "Title",
            "channel": "Creator",
            "url": "https://youtu.be/new",
        }]

    cog._get_recent_videos = fetch_video
    data = run_poll(
        monkeypatch,
        cog,
        [row(1, youtube_channel_id="UC1"), row(2, youtube_channel_id="UC2")],
    )
    by_id = {item["id"]: item for item in data["announcements"]}
    assert by_id[1]["last_video_id"] is None
    assert by_id[2]["last_video_id"] == "new"


def test_channel_resolution_cancellation_is_propagated(monkeypatch):
    cog = make_cog()
    cog._resolve_channel_id = AsyncMock(side_effect=asyncio.CancelledError())
    monkeypatch.setattr(youtube_module.store, "load", lambda: {"announcements": [row(1)]})
    monkeypatch.setattr(
        youtube_module.integration_config,
        "get_youtube_api_key",
        lambda guild_id: "api-key-123",
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cog._poll_youtube_announcements())


def test_latest_video_cancellation_is_propagated(monkeypatch):
    cog = make_cog()
    cog._get_recent_videos = AsyncMock(side_effect=asyncio.CancelledError())
    monkeypatch.setattr(
        youtube_module.store,
        "load",
        lambda: {"announcements": [row(1, youtube_channel_id="UC1")]},
    )
    monkeypatch.setattr(
        youtube_module.integration_config,
        "get_youtube_api_key",
        lambda guild_id: "api-key-123",
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cog._poll_youtube_announcements())



def test_failed_state_write_retries_without_duplicate_announcement(monkeypatch):
    cog = make_cog()
    video = [{
        "video_id": "new-video",
        "title": "New video",
        "channel": "Creator",
        "url": "https://youtu.be/new-video",
    }]
    cog._get_recent_videos = AsyncMock(return_value=video)
    cog._send_announcement = AsyncMock(return_value=True)
    persisted = [row(1, youtube_channel_id="UC1", last_video_id="old")]
    writes = {"count": 0}

    monkeypatch.setattr(youtube_module.store, "load", lambda: {
        "announcements": [dict(item) for item in persisted]
    })
    monkeypatch.setattr(
        youtube_module.integration_config,
        "get_youtube_api_key",
        lambda guild_id: "api-key-123",
    )

    def transaction(mutator):
        writes["count"] += 1
        if writes["count"] == 1:
            return False, None
        current = {"announcements": [dict(item) for item in persisted]}
        mutator(current)
        persisted[:] = current["announcements"]
        return True, None

    monkeypatch.setattr(youtube_module.store, "transaction", transaction)

    asyncio.run(cog._poll_youtube_announcements())
    cog._send_announcement.assert_awaited_once()
    assert (7, 1) in cog._pending_state_updates

    asyncio.run(cog._poll_youtube_announcements())
    cog._send_announcement.assert_awaited_once()
    assert persisted[0]["last_video_id"] == "new-video"
    assert cog._pending_state_updates == {}


def test_multiple_uploads_are_announced_oldest_first(monkeypatch):
    cog = make_cog()
    videos = [
        {"video_id": "video-3", "title": "Third", "channel": "Creator", "url": "https://youtu.be/video-3"},
        {"video_id": "video-2", "title": "Second", "channel": "Creator", "url": "https://youtu.be/video-2"},
        {"video_id": "video-1", "title": "First", "channel": "Creator", "url": "https://youtu.be/video-1"},
    ]
    cog._get_recent_videos = AsyncMock(return_value=videos)
    sent = []

    async def send(announcement, video):
        sent.append(video["video_id"])
        return True

    cog._send_announcement = send
    data = run_poll(monkeypatch, cog, [row(1, youtube_channel_id="UC1", last_video_id="video-1")])

    assert sent == ["video-2", "video-3"]
    assert data["announcements"][0]["last_video_id"] == "video-3"


def test_catchup_is_bounded_when_previous_marker_is_outside_window(monkeypatch):
    cog = make_cog()
    videos = [
        {"video_id": f"video-{index}", "title": str(index), "channel": "Creator", "url": f"https://youtu.be/video-{index}"}
        for index in range(10, 0, -1)
    ]
    cog._get_recent_videos = AsyncMock(return_value=videos)
    sent = []

    async def send(announcement, video):
        sent.append(video["video_id"])
        return True

    cog._send_announcement = send
    data = run_poll(monkeypatch, cog, [row(1, youtube_channel_id="UC1", last_video_id="video-older-than-window")])

    assert sent == [f"video-{index}" for index in range(1, 11)]
    assert len(sent) == youtube_module.MAX_CATCHUP_VIDEOS
    assert data["announcements"][0]["last_video_id"] == "video-10"


def test_catchup_persists_progress_when_a_later_send_fails(monkeypatch):
    cog = make_cog()
    videos = [
        {"video_id": "video-4", "title": "Fourth", "channel": "Creator", "url": "https://youtu.be/video-4"},
        {"video_id": "video-3", "title": "Third", "channel": "Creator", "url": "https://youtu.be/video-3"},
        {"video_id": "video-2", "title": "Second", "channel": "Creator", "url": "https://youtu.be/video-2"},
        {"video_id": "video-1", "title": "First", "channel": "Creator", "url": "https://youtu.be/video-1"},
    ]
    cog._get_recent_videos = AsyncMock(return_value=videos)
    cog._send_announcement = AsyncMock(side_effect=[True, False])
    data = run_poll(monkeypatch, cog, [row(1, youtube_channel_id="UC1", last_video_id="video-1")])

    assert cog._send_announcement.await_count == 2
    assert data["announcements"][0]["last_video_id"] == "video-2"



def test_recent_video_lookup_requests_bounded_playlist_window(monkeypatch):
    cog = make_cog()
    cog._get_uploads_playlist = AsyncMock(return_value="uploads-1")
    payload = {
        "items": [
            {
                "contentDetails": {"videoId": "new"},
                "snippet": {"title": "New", "channelTitle": "Creator"},
            },
            {
                "contentDetails": {"videoId": "old"},
                "snippet": {"title": "Old", "channelTitle": "Creator"},
            },
        ]
    }
    api_get = AsyncMock(return_value=(payload, 200))
    cog._api_get = api_get

    videos = asyncio.run(cog._get_recent_videos(object(), "api-key-123", "UC1"))

    assert [item["video_id"] for item in videos] == ["new", "old"]
    assert api_get.await_args.args[2] == "youtube/v3/playlistItems"
    assert api_get.await_args.args[3]["maxResults"] == youtube_module.MAX_CATCHUP_VIDEOS



def test_each_successful_catchup_send_is_persisted_before_the_next_send(monkeypatch):
    cog = make_cog()
    videos = [
        {"video_id": "video-3", "title": "Third", "channel": "Creator", "url": "https://youtu.be/video-3"},
        {"video_id": "video-2", "title": "Second", "channel": "Creator", "url": "https://youtu.be/video-2"},
        {"video_id": "video-1", "title": "First", "channel": "Creator", "url": "https://youtu.be/video-1"},
    ]
    cog._get_recent_videos = AsyncMock(return_value=videos)
    persisted_markers = []

    async def send(announcement, video):
        persisted_markers.append(current_state[0]["last_video_id"])
        return True

    current_state = [row(1, youtube_channel_id="UC1", last_video_id="video-1")]
    monkeypatch.setattr(
        youtube_module.store,
        "load",
        lambda: {"announcements": [dict(current_state[0])]},
    )

    def transaction(mutator):
        data = {"announcements": [dict(current_state[0])]}
        mutator(data)
        current_state[0] = data["announcements"][0]
        return True, None

    monkeypatch.setattr(youtube_module.store, "transaction", transaction)
    monkeypatch.setattr(
        youtube_module.integration_config,
        "get_youtube_api_key",
        lambda guild_id: "api-key-123",
    )
    cog._send_announcement = send

    async def checked_send(announcement, video):
        result = await send(announcement, video)
        assert current_state[0]["last_video_id"] == video["video_id"]
        return result

    cog._send_announcement = checked_send
    asyncio.run(YouTubeCog.youtube_task.coro(cog))

    assert current_state[0]["last_video_id"] == "video-3"
