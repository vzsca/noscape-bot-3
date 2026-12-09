from types import SimpleNamespace

from cogs.api_config import _is_authorized


def interaction(guild_id=10, user_id=20, administrator=True):
    return SimpleNamespace(
        guild_id=guild_id,
        user=SimpleNamespace(
            id=user_id,
            guild_permissions=SimpleNamespace(administrator=administrator),
        ),
    )


def test_api_modal_authorizes_original_admin_in_original_guild():
    assert _is_authorized(interaction(), guild_id=10, author_id=20)


def test_api_modal_rejects_different_user():
    assert not _is_authorized(interaction(user_id=21), guild_id=10, author_id=20)


def test_api_modal_rejects_different_guild():
    assert not _is_authorized(interaction(guild_id=11), guild_id=10, author_id=20)


def test_api_modal_rejects_user_without_admin_permission():
    assert not _is_authorized(interaction(administrator=False), guild_id=10, author_id=20)


def test_api_modal_rejects_dm_interaction():
    assert not _is_authorized(interaction(guild_id=None), guild_id=10, author_id=20)


def test_announcement_setup_rejects_parallel_sessions_for_same_user():
    from discord.ext import commands

    from cogs.annonce import AnnonceCog

    command = AnnonceCog.create_annonce
    assert command._max_concurrency is not None
    assert command._max_concurrency.number == 1
    assert command._max_concurrency.per is commands.BucketType.user
    assert command._max_concurrency.wait is False



def test_api_configuration_view_is_bound_to_original_guild_and_admin():
    from cogs.api_config import OpenAPIView, TwitchAPIView

    view = OpenAPIView(guild_id=10, author_id=20, modal=TwitchAPIView(10, 20))

    assert view.guild_id == 10
    assert view.author_id == 20
    assert not _is_authorized(interaction(guild_id=11), view.guild_id, view.author_id)
    assert not _is_authorized(interaction(administrator=False), view.guild_id, view.author_id)


def test_api_configuration_view_disables_button_after_timeout():
    import asyncio
    from unittest.mock import AsyncMock

    from cogs.api_config import OpenAPIView, TwitchAPIView

    view = OpenAPIView(guild_id=10, author_id=20, modal=TwitchAPIView(10, 20))
    message = SimpleNamespace(edit=AsyncMock())
    view.message = message

    asyncio.run(view.on_timeout())

    assert all(item.disabled for item in view.children)
    message.edit.assert_awaited_once_with(view=view)


def test_api_status_handles_unreadable_credentials_without_leaking_details(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from cogs import api_config

    def fail(_guild_id):
        raise RuntimeError("sensitive storage detail")

    monkeypatch.setattr(api_config.integration_config, "get_twitch_credentials", fail)
    monkeypatch.setattr(api_config.integration_config, "get_youtube_api_key", fail)

    ctx = SimpleNamespace(
        guild=SimpleNamespace(id=10),
        send=AsyncMock(),
    )
    cog = api_config.APIConfigCog(bot=SimpleNamespace())

    asyncio.run(api_config.APIConfigCog.api_status.callback(cog, ctx))

    ctx.send.assert_awaited_once_with(
        "❌ Unable to read this server's API configuration safely."
    )
