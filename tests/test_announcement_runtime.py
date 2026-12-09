"""Runtime coordination for guild-scoped announcement operations."""

import asyncio
from types import SimpleNamespace

import announcement_runtime


def test_operation_lock_is_shared_per_announcement_and_bot():
    bot = SimpleNamespace()

    first = announcement_runtime.operation_lock(bot, 10, 4)
    same = announcement_runtime.operation_lock(bot, 10, 4)
    other_announcement = announcement_runtime.operation_lock(bot, 10, 5)
    other_guild = announcement_runtime.operation_lock(bot, 11, 4)
    other_bot = announcement_runtime.operation_lock(SimpleNamespace(), 10, 4)

    assert first is same
    assert first is not other_announcement
    assert first is not other_guild
    assert first is not other_bot


def test_is_current_announcement_rejects_deleted_or_replaced_records(monkeypatch):
    snapshot = {
        "guild_id": 10,
        "id": 4,
        "type": "youtube",
        "source_url": "https://youtube.com/@channel",
        "channel_id": 99,
        "message": "New video: {title}",
    }

    monkeypatch.setattr(
        announcement_runtime.store,
        "load",
        lambda: {
            "announcements": [
                {
                    **snapshot,
                    "source_url": "https://youtube.com/@different-channel",
                }
            ]
        },
    )
    assert not asyncio.run(announcement_runtime.is_current_announcement(snapshot))

    monkeypatch.setattr(
        announcement_runtime.store,
        "load",
        lambda: {"announcements": []},
    )
    assert not asyncio.run(announcement_runtime.is_current_announcement(snapshot))


def test_is_current_announcement_accepts_matching_record(monkeypatch):
    snapshot = {
        "guild_id": 10,
        "id": 4,
        "type": "twitch",
        "source_url": "https://twitch.tv/channel",
        "channel_id": 99,
        "message": "Live: {title}",
        "was_live": False,
    }
    monkeypatch.setattr(
        announcement_runtime.store,
        "load",
        lambda: {"announcements": [dict(snapshot)]},
    )

    assert asyncio.run(announcement_runtime.is_current_announcement(snapshot))
