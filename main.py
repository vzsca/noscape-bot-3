"""Noscape Bot 3 entry point."""
import asyncio
import logging
import os
import sys

import discord
from discord.ext import commands
from dotenv import load_dotenv

from command_errors import handle_command_error

load_dotenv(override=False)
_handlers = [logging.StreamHandler()]
_log_file = os.getenv("NOSCAPE_LOG_FILE", "").strip()
if _log_file:
    from logging.handlers import RotatingFileHandler
    _handlers.append(RotatingFileHandler(_log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"))
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", handlers=_handlers)
logger = logging.getLogger("noscape-bot-3")
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
if not TOKEN:
    logger.critical("DISCORD_TOKEN is missing.")
    sys.exit(1)

intents = discord.Intents.default()
intents.guilds = True
intents.messages = True
intents.message_content = True


class NoscapeBot(commands.Bot):
    async def setup_hook(self):
        await super().setup_hook()
        try:
            synced = await self.tree.sync()
            logger.info("Synced %d application command(s).", len(synced))
        except discord.HTTPException:
            logger.exception("Could not sync application commands.")


bot = NoscapeBot(
    command_prefix=os.getenv("BOT_PREFIX", "n!").strip() or "n!",
    intents=intents,
    help_command=None,
)


@bot.event
async def on_ready():
    logger.info("Logged in as %s (ID: %s)", bot.user, bot.user.id if bot.user else "unknown")


@bot.event
async def on_command_error(ctx, error):
    await handle_command_error(ctx, error)


async def main():
    async with bot:
        for extension in ("cogs.api_config", "cogs.annonce", "cogs.twitch", "cogs.youtube"):
            await bot.load_extension(extension)
            logger.info("Extension loaded: %s", extension)
        await bot.start(TOKEN)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except discord.LoginFailure:
        logger.critical("Discord login failed: token is invalid.")
        sys.exit(1)
    except KeyboardInterrupt:
        logger.info("Bot stopped.")
    except Exception:
        logger.exception("The bot stopped due to an unhandled error.")
        sys.exit(1)
