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
            "⏳ Une configuration est déjà en cours pour toi. "
            "Termine-la ou attends son expiration avant d'en relancer une."
        )

    if isinstance(error, commands.CommandOnCooldown):
        return await ctx.send(
            f"⏳ Réessaie dans {error.retry_after:.1f} seconde(s)."
        )

    if isinstance(error, commands.MissingPermissions):
        return await ctx.send("❌ Tu n'as pas les permissions nécessaires pour cette commande.")

    if isinstance(error, commands.BotMissingPermissions):
        return await ctx.send("❌ Il me manque des permissions Discord pour effectuer cette action.")

    if isinstance(error, commands.NoPrivateMessage):
        return await ctx.send("❌ Cette commande doit être utilisée dans un serveur.")

    if isinstance(error, commands.MissingRequiredArgument):
        return await ctx.send(f"❌ Argument manquant : `{error.param.name}`.")

    if isinstance(error, commands.BadArgument):
        return await ctx.send("❌ Un argument est invalide. Vérifie la syntaxe de la commande.")

    if isinstance(error, commands.CheckFailure):
        return await ctx.send("❌ Tu ne peux pas utiliser cette commande dans ce contexte.")

    original = error.original if isinstance(error, commands.CommandInvokeError) else error
    command_name = getattr(ctx.command, "qualified_name", "unknown")
    logger.error(
        "Unhandled command failure (command=%s, error_type=%s).",
        command_name,
        type(original).__name__,
    )
    return await ctx.send(
        "❌ Une erreur interne a empêché l'exécution de la commande. "
        "L'incident a été enregistré."
    )
