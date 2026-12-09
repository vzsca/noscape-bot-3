"""Safe, user-facing handling for prefix-command errors."""

import logging

from discord.ext import commands

logger = logging.getLogger("noscape-bot-3")


async def handle_command_error(ctx, error):
    """Reply with actionable, non-sensitive messages for expected command errors."""
    if isinstance(error, commands.CommandNotFound):
        return

    if isinstance(error, commands.MaxConcurrencyReached):
        return await ctx.send(
            "⏳ You already have an announcement setup in progress. "
            "Finish it or wait for it to expire before starting another."
        )

    if isinstance(error, commands.CommandOnCooldown):
        return await ctx.send(
            f"⏳ Please try again in {error.retry_after:.1f} second(s)."
        )

    if isinstance(error, commands.MissingPermissions):
        return await ctx.send("❌ You do not have the permissions required to use this command.")

    if isinstance(error, commands.BotMissingPermissions):
        return await ctx.send("❌ I am missing the Discord permissions required to perform this action.")

    if isinstance(error, commands.NoPrivateMessage):
        return await ctx.send("❌ This command can only be used in a server.")

    if isinstance(error, commands.MissingRequiredArgument):
        return await ctx.send(f"❌ Missing argument: `{error.param.name}`.")

    if isinstance(error, commands.BadArgument):
        return await ctx.send("❌ One of the arguments is invalid. Check the command syntax.")

    if isinstance(error, commands.CheckFailure):
        return await ctx.send("❌ You cannot use this command in this context.")

    original = error.original if isinstance(error, commands.CommandInvokeError) else error
    command_name = getattr(ctx.command, "qualified_name", "unknown")
    logger.error(
        "Unhandled command failure (command=%s, error_type=%s).",
        command_name,
        type(original).__name__,
    )
    return await ctx.send(
        "❌ An internal error prevented the command from running. "
        "The incident has been logged."
    )
