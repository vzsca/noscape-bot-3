"""Guild-isolated announcement management."""

import asyncio
import logging
from urllib.parse import urlparse

import discord
from discord.ext import commands

import announcement_store as store
from announcement_runtime import is_current_announcement, operation_lock
import integration_config
from safe_json import JsonStoreError
from discord_delivery import can_send_to_channel

logger = logging.getLogger("noscape-bot-3")


class AnnonceCog(commands.Cog, name="Announcements"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @staticmethod
    def _detect_platform(url: str) -> str | None:
        try:
            parsed = urlparse(url.strip())
            if parsed.scheme not in {"http", "https"}:
                return None
            if parsed.username is not None or parsed.password is not None or parsed.port not in {None, 80, 443}:
                return None
            host = parsed.hostname
            if not host:
                return None
            if host in {"twitch.tv", "www.twitch.tv"}:
                return "twitch"
            if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
                return "youtube"
        except ValueError:
            pass
        return None

    @commands.command(name="create_annonce")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.max_concurrency(1, per=commands.BucketType.user, wait=False)
    async def create_annonce(self, ctx):
        def check(message: discord.Message) -> bool:
            return message.author.id == ctx.author.id and message.channel.id == ctx.channel.id

        await ctx.send("📢 Send the Twitch or YouTube channel URL. You have **1 minute**.")
        try:
            response = await self.bot.wait_for("message", timeout=60, check=check)
        except TimeoutError:
            return await ctx.send("⏰ Time expired.")
        source_url = response.content.strip()
        platform = self._detect_platform(source_url)
        if not platform:
            return await ctx.send("❌ Unsupported Twitch/YouTube URL.")
        try:
            configured = await asyncio.to_thread(integration_config.is_configured, ctx.guild.id, platform)
        except JsonStoreError:
            logger.exception("Could not read API configuration for guild %s", ctx.guild.id)
            return await ctx.send("❌ Unable to read this server's API configuration safely.")
        if not configured:
            return await ctx.send(
                f"❌ No valid **{platform}** API is configured for this server. "
                f"Use `n!set_api {'yt' if platform == 'youtube' else 'twitch'}` before creating the announcement."
            )

        placeholders = "`{streamer}` `{title}` `{game}` `{url}`" if platform == "twitch" else "`{channel}` `{title}` `{url}`"
        await ctx.send(f"💬 Send the announcement message. Available placeholders: {placeholders}\nYou have **1 minute**.")
        try:
            response = await self.bot.wait_for("message", timeout=60, check=check)
        except TimeoutError:
            return await ctx.send("⏰ Time expired.")
        message = response.content.strip()
        if not message:
            return await ctx.send("❌ The announcement message cannot be empty.")

        await ctx.send("📢 Mention the Discord target channel (for example `#announcements`). You have **1 minute**.")

        def channel_check(m: discord.Message) -> bool:
            return check(m) and bool(m.channel_mentions) and m.channel_mentions[0].guild.id == ctx.guild.id

        try:
            response = await self.bot.wait_for("message", timeout=60, check=channel_check)
        except TimeoutError:
            return await ctx.send("⏰ Time expired.")

        target = response.channel_mentions[0]
        me = ctx.guild.me
        if me is None or getattr(target.guild, "id", None) != ctx.guild.id:
            return await ctx.send("❌ The selected channel does not belong to this server.")
        if not can_send_to_channel(target, me):
            return await ctx.send(
                "❌ I need permission to view and send messages in that channel."
            )

        def add_announcement(data):
            return store.add(data, {
                "guild_id": ctx.guild.id,
                "type": platform,
                "source_url": source_url,
                "message": message,
                "channel_id": target.id,
                "was_live": None,
                "last_video_id": None,
            })

        try:
            saved, announcement = await asyncio.to_thread(store.transaction, add_announcement)
        except JsonStoreError:
            logger.exception("Could not create announcement for guild %s", ctx.guild.id)
            return await ctx.send("❌ Unable to update the announcement configuration safely.")
        if not saved or not announcement:
            return await ctx.send("❌ Failed to save the announcement.")

        await ctx.send(f"✅ Announcement `{announcement['id']}` created for **{ctx.guild.name}** in {target.mention}.")

    @staticmethod
    def _build_announcement_embeds(announcements, guild_name):
        """Build bounded embeds that respect Discord's per-embed character limits."""
        page_size = 5
        page_count = max(1, (len(announcements) + page_size - 1) // page_size)
        embeds = []

        for page_index in range(page_count):
            page = announcements[page_index * page_size:(page_index + 1) * page_size]
            embed = discord.Embed(
                title=f"📢 Announcements — {guild_name}",
                description=f"**{len(announcements)}** configured on this server. Page {page_index + 1}/{page_count}.",
                color=discord.Color.purple(),
            )
            for announcement in page:
                announcement_id = announcement.get("id", "unknown")
                announcement_type = str(announcement.get("type", "unknown")).capitalize()
                channel_id = announcement.get("channel_id")
                channel = f"<#{channel_id}>" if channel_id else "Unknown"
                status = (
                    "🟢 LIVE"
                    if announcement.get("type") == "twitch" and announcement.get("was_live")
                    else "🟢 Enabled"
                )
                source = str(announcement.get("source_url") or "Unknown")[:250]
                message = str(announcement.get("message") or "No message")[:400]
                value = (
                    f"**Source:** {source}\n"
                    f"**Channel:** {channel}\n"
                    f"**Status:** {status}\n"
                    f"**Message:** {message}"
                )
                embed.add_field(
                    name=f"#{announcement_id} — {announcement_type}"[:256],
                    value=value[:1024],
                    inline=False,
                )
            embeds.append(embed)

        return embeds

    @commands.command(name="annonces")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def annonces(self, ctx):
        try:
            data = await asyncio.to_thread(store.load)
        except JsonStoreError:
            logger.exception("Could not load announcements for guild %s", ctx.guild.id)
            return await ctx.send("❌ Unable to read the announcement configuration safely.")
        announcements = store.for_guild(data, ctx.guild.id)
        if not announcements:
            return await ctx.send("📭 No announcements are configured on this server.")
        for embed in self._build_announcement_embeds(announcements, ctx.guild.name):
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="test_annonce")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def test_annonce(self, ctx, announcement_id: int):
        try:
            data = await asyncio.to_thread(store.load)
        except JsonStoreError:
            logger.exception("Could not load announcement %s for guild %s", announcement_id, ctx.guild.id)
            return await ctx.send("❌ Unable to read the announcement configuration safely.")
        announcement = store.find(data, ctx.guild.id, announcement_id)
        if not announcement:
            return await ctx.send(f"❌ Announcement `{announcement_id}` not found on this server.")
        cog = self.bot.get_cog("Twitch" if announcement.get("type") == "twitch" else "YouTube")
        test = getattr(cog, "test_announcement", None) if cog else None
        if not test:
            return await ctx.send("❌ The required integration is not loaded.")
        async with operation_lock(self.bot, ctx.guild.id, announcement_id):
            if not await is_current_announcement(announcement):
                return await ctx.send(f"❌ Announcement `{announcement_id}` was changed or deleted.")
            try:
                success = await test(announcement)
            except Exception:
                logger.exception("Announcement test failed for guild %s, announcement %s", ctx.guild.id, announcement_id)
                success = False
        await ctx.send("✅ Test announcement sent." if success else "❌ Unable to send the test announcement.")

    @commands.command(name="delete_annonce")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def delete_annonce(self, ctx, announcement_id: int):
        def remove_announcement(data):
            return store.remove(data, ctx.guild.id, announcement_id)
        async with operation_lock(self.bot, ctx.guild.id, announcement_id):
            try:
                saved, removed = await asyncio.to_thread(store.transaction, remove_announcement)
            except JsonStoreError:
                logger.exception("Could not delete announcement %s for guild %s", announcement_id, ctx.guild.id)
                return await ctx.send("❌ Unable to update the announcement configuration safely.")
        if not saved:
            return await ctx.send("❌ Failed to save the configuration.")
        if not removed:
            return await ctx.send(f"❌ Announcement `{announcement_id}` not found on this server.")
        await ctx.send(f"🗑️ Announcement `{announcement_id}` deleted from **{ctx.guild.name}**.")


async def setup(bot: commands.Bot):
    await bot.add_cog(AnnonceCog(bot))
