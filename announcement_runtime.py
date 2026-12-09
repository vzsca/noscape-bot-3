"""Coordinate announcement delivery with administrator deletion."""

import asyncio

import announcement_store as store

_IDENTITY_FIELDS = ("type", "source_url", "channel_id", "message")


def operation_lock(bot, guild_id: int, announcement_id: int) -> asyncio.Lock:
    """Return the shared in-process lock for one guild-scoped announcement."""
    locks = getattr(bot, "_announcement_operation_locks", None)
    if locks is None:
        locks = {}
        setattr(bot, "_announcement_operation_locks", locks)
    key = (int(guild_id), int(announcement_id))
    return locks.setdefault(key, asyncio.Lock())


async def is_current_announcement(snapshot: dict) -> bool:
    """Fail closed if the configured announcement was deleted or replaced."""
    guild_id = int(snapshot["guild_id"])
    announcement_id = int(snapshot["id"])
    data = await asyncio.to_thread(store.load)
    current = store.find(data, guild_id, announcement_id)
    if current is None:
        return False
    return all(current.get(field) == snapshot.get(field) for field in _IDENTITY_FIELDS)
