"""Guild API credential configuration commands."""

import asyncio
import logging

import discord
from discord.ext import commands

import api_credentials
import integration_config

logger = logging.getLogger("noscape-bot-3")


def _is_authorized(interaction: discord.Interaction, guild_id: int, author_id: int) -> bool:
    member = interaction.user
    permissions = getattr(member, "guild_permissions", None)
    return (
        interaction.guild_id == guild_id
        and interaction.user.id == author_id
        and permissions is not None
        and permissions.administrator
    )


class TwitchAPIView(discord.ui.Modal, title="Configure Twitch"):
    client_id = discord.ui.TextInput(label="Client ID", min_length=8, max_length=512)
    client_secret = discord.ui.TextInput(label="Client Secret", min_length=8, max_length=512)

    def __init__(self, guild_id: int, author_id: int):
        super().__init__()
        self.guild_id = guild_id
        self.author_id = author_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _is_authorized(interaction, self.guild_id, self.author_id):
            return await interaction.response.send_message("❌ You are not authorized to configure this server.", ephemeral=True)
        client_id = str(self.client_id.value).strip()
        client_secret = str(self.client_secret.value).strip()
        if not client_id or not client_secret or "\x00" in client_id or "\x00" in client_secret:
            return await interaction.response.send_message("❌ Invalid Twitch credentials.", ephemeral=True)
        try:
            await asyncio.to_thread(
                api_credentials.set_credentials,
                self.guild_id,
                "twitch",
                {"client_id": client_id, "client_secret": client_secret},
            )
        except (OSError, ValueError, RuntimeError):
            return await interaction.response.send_message("❌ Could not safely save Twitch credentials.", ephemeral=True)
        await interaction.response.send_message("✅ Twitch API configured for this server.", ephemeral=True)


class YouTubeAPIView(discord.ui.Modal, title="Configure YouTube"):
    api_key = discord.ui.TextInput(label="API Key", min_length=8, max_length=512)

    def __init__(self, guild_id: int, author_id: int):
        super().__init__()
        self.guild_id = guild_id
        self.author_id = author_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _is_authorized(interaction, self.guild_id, self.author_id):
            return await interaction.response.send_message("❌ You are not authorized to configure this server.", ephemeral=True)
        key = str(self.api_key.value).strip()
        if not key or "\x00" in key:
            return await interaction.response.send_message("❌ Invalid YouTube API key.", ephemeral=True)
        try:
            await asyncio.to_thread(
                api_credentials.set_credentials,
                self.guild_id,
                "youtube",
                {"api_key": key},
            )
        except (OSError, ValueError, RuntimeError):
            return await interaction.response.send_message("❌ Could not safely save YouTube credentials.", ephemeral=True)
        await interaction.response.send_message("✅ YouTube API configured for this server.", ephemeral=True)


class OpenAPIView(discord.ui.View):
    def __init__(self, guild_id: int, author_id: int, modal: discord.ui.Modal):
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.author_id = author_id
        self.modal = modal
        self.message: discord.Message | None = None

    @discord.ui.button(label="Configure", style=discord.ButtonStyle.primary)
    async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _is_authorized(interaction, self.guild_id, self.author_id):
            return await interaction.response.send_message(
                "❌ You are not authorized to configure this server.",
                ephemeral=True,
            )
        await interaction.response.send_modal(self.modal)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is None:
            return
        try:
            await self.message.edit(view=self)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            logger.debug("Could not disable expired API configuration view.")


class APIConfigCog(commands.Cog, name="API Configuration"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(name="set_api", description="Configure the Twitch or YouTube API for this server.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def set_api(self, ctx, platform: str):
        platform = platform.lower().strip()
        if platform not in {"twitch", "yt", "youtube"}:
            return await ctx.send("❌ Usage: `n!set_api twitch` or `n!set_api yt`.")
        modal = TwitchAPIView(ctx.guild.id, ctx.author.id) if platform == "twitch" else YouTubeAPIView(ctx.guild.id, ctx.author.id)
        view = OpenAPIView(ctx.guild.id, ctx.author.id, modal)
        view.message = await ctx.send(
            f"🔐 **{platform} configuration:** click the button and enter your API credentials in the form.",
            view=view,
        )

    @commands.hybrid_command(name="api_status", description="Show the API configuration status for this server.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def api_status(self, ctx):
        guild_id = ctx.guild.id
        try:
            twitch_credentials, youtube_key = await asyncio.gather(
                asyncio.to_thread(integration_config.get_twitch_credentials, guild_id),
                asyncio.to_thread(integration_config.get_youtube_api_key, guild_id),
            )
        except (OSError, ValueError, RuntimeError) as exc:
            logger.warning(
                "Could not read API configuration status for guild %s (%s).",
                guild_id,
                type(exc).__name__,
            )
            return await ctx.send("❌ Unable to read this server's API configuration safely.")
        twitch = bool(twitch_credentials)
        youtube = bool(youtube_key)
        await ctx.send(f"🔑 API status — Twitch: {'🟢 configured' if twitch else '🔴 missing'} | YouTube: {'🟢 configured' if youtube else '🔴 missing'}")

    @commands.hybrid_command(name="clear_api", description="Remove the Twitch or YouTube API configuration for this server.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def clear_api(self, ctx, platform: str):
        platform = platform.lower().strip()
        if platform == "yt":
            platform = "youtube"
        if platform not in {"twitch", "youtube"}:
            return await ctx.send("❌ Usage: `n!clear_api twitch` or `n!clear_api yt`.")
        try:
            removed = await asyncio.to_thread(api_credentials.remove, ctx.guild.id, platform)
        except (OSError, ValueError, RuntimeError):
            return await ctx.send("❌ Could not safely update API credentials.")
        await ctx.send("🗑️ API configuration removed." if removed else "ℹ️ No API configuration found.")


async def setup(bot: commands.Bot):
    await bot.add_cog(APIConfigCog(bot))
