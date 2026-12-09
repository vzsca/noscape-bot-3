"""Safe resolution of guild-scoped Discord channels."""

import logging

import discord

logger = logging.getLogger("noscape-bot-3")


async def resolve_guild_channel(bot, guild_id, channel_id):
    """Resolve a cached or uncached channel and enforce its guild boundary."""
    try:
        channel_id = int(channel_id)
        guild_id = int(guild_id)
    except (TypeError, ValueError):
        return None

    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            logger.warning(
                "Could not resolve announcement channel (guild=%s, channel=%s, error=%s).",
                guild_id,
                channel_id,
                type(exc).__name__,
            )
            return None

    if getattr(getattr(channel, "guild", None), "id", None) != guild_id:
        logger.warning(
            "Blocked announcement channel outside configured guild (guild=%s, channel=%s).",
            guild_id,
            channel_id,
        )
        return None
    return channel


def can_send_to_channel(channel, member):
    """Check visibility and the correct send permission for text channels or threads."""
    if member is None:
        return False
    permissions = channel.permissions_for(member)
    if not permissions.view_channel:
        return False
    if isinstance(channel, discord.Thread):
        return permissions.send_messages_in_threads
    return permissions.send_messages
