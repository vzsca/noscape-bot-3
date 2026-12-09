"""Discord channel resolution and permission regression tests."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from discord_delivery import can_send_to_channel, resolve_guild_channel


def channel(guild_id=7):
    return SimpleNamespace(guild=SimpleNamespace(id=guild_id))


def test_cached_channel_is_used_without_fetching():
    cached = channel()
    bot = SimpleNamespace(get_channel=Mock(return_value=cached), fetch_channel=AsyncMock())

    result = asyncio.run(resolve_guild_channel(bot, 7, 9))

    assert result is cached
    bot.fetch_channel.assert_not_awaited()


def test_uncached_channel_is_fetched():
    fetched = channel()
    bot = SimpleNamespace(get_channel=Mock(return_value=None), fetch_channel=AsyncMock(return_value=fetched))

    result = asyncio.run(resolve_guild_channel(bot, 7, 9))

    assert result is fetched
    bot.fetch_channel.assert_awaited_once_with(9)


def test_channel_from_another_guild_is_rejected():
    bot = SimpleNamespace(
        get_channel=Mock(return_value=None),
        fetch_channel=AsyncMock(return_value=channel(guild_id=8)),
    )

    result = asyncio.run(resolve_guild_channel(bot, 7, 9))

    assert result is None


def test_invalid_channel_id_is_rejected_without_fetching():
    bot = SimpleNamespace(get_channel=Mock(), fetch_channel=AsyncMock())

    assert asyncio.run(resolve_guild_channel(bot, 7, "not-an-id")) is None
    bot.get_channel.assert_not_called()
    bot.fetch_channel.assert_not_awaited()


def test_channel_send_requires_view_and_send_permissions():
    member = object()
    target = SimpleNamespace(
        permissions_for=Mock(
            return_value=SimpleNamespace(view_channel=True, send_messages=True)
        )
    )

    assert can_send_to_channel(target, member)


def test_channel_send_rejected_when_view_permission_is_missing():
    member = object()
    target = SimpleNamespace(
        permissions_for=Mock(
            return_value=SimpleNamespace(view_channel=False, send_messages=True)
        )
    )

    assert not can_send_to_channel(target, member)


def test_channel_send_rejected_when_member_is_missing():
    target = SimpleNamespace(permissions_for=Mock())

    assert not can_send_to_channel(target, None)
    target.permissions_for.assert_not_called()
