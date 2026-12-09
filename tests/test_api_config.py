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
