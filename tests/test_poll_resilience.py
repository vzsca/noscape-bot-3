import asyncio
from unittest.mock import AsyncMock

from cogs.twitch import TwitchCog
from cogs.youtube import YouTubeCog


def test_twitch_polling_loop_survives_unexpected_exception(caplog):
    cog = TwitchCog.__new__(TwitchCog)
    cog._poll_twitch_announcements = AsyncMock(side_effect=RuntimeError("temporary storage failure"))

    asyncio.run(TwitchCog.twitch_task.coro(cog))

    cog._poll_twitch_announcements.assert_awaited_once()
    assert "next cycle will retry" in caplog.text


def test_youtube_polling_loop_survives_unexpected_exception(caplog):
    cog = YouTubeCog.__new__(YouTubeCog)
    cog._poll_youtube_announcements = AsyncMock(side_effect=RuntimeError("temporary storage failure"))

    asyncio.run(YouTubeCog.youtube_task.coro(cog))

    cog._poll_youtube_announcements.assert_awaited_once()
    assert "next cycle will retry" in caplog.text
